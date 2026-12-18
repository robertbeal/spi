#!/bin/sh
# Builds dist/spi-<version>-<arch>.img.xz (plus the update bundle) for the CPU it runs on.
# Run it in an Alpine container of the target architecture, for example:
#
#   podman run --rm --platform linux/arm64  -v "$PWD:/src" -w /src alpine:3.25 ./build.sh
#   podman run --rm --platform linux/arm/v7 -v "$PWD:/src" -w /src alpine:3.25 ./build.sh
#
# (docker works the same. Another CPU than your own needs qemu-user-static.)
set -eu
cd "$(dirname "$0")"

# renovate: datasource=docker depName=alpine
ALPINE_VERSION=${ALPINE_VERSION:-3.25.0}
# renovate: datasource=pypi depName=sendspin
SENDSPIN_VERSION=${SENDSPIN_VERSION:-9.1.0}
# The C++ player, built next to the Python one so it can be tried before it replaces it.
# renovate: datasource=github-tags depName=Sendspin/sendspin-cpp-cli
SENDSPIN_CLI_VERSION=${SENDSPIN_CLI_VERSION:-v1.0.1}

arch=$(apk --print-arch)
version=$(cat VERSION)
work=/tmp/spi-build
out=$PWD/dist
# The boot partition holds whole systems side by side, see overlay/usr/local/bin/spi-update.
# $work/sd is the partition's top level, $work/slot is one system, later copied to slots/<version>.
slot=$work/slot
updater=overlay/usr/local/bin/spi-update
# e.g. https://cdn.alpinelinux.org/v3.25
mirror=$(sed -n 's|/main$||p' /etc/apk/repositories | head -n 1)

say() { echo "==> $*"; }
die() { echo "ERROR: $*" >&2; exit 1; }

check_container() {
	case $(cat /etc/alpine-release) in
	"${ALPINE_VERSION%.*}".*) ;;
	*) die "building Alpine $ALPINE_VERSION needs the alpine:${ALPINE_VERSION%.*} container, this is $(cat /etc/alpine-release)" ;;
	esac
}

install_build_tools() {
	apk add -q --no-cache curl tar xz mtools e2fsprogs sfdisk squashfs-tools \
		build-base python3-dev py3-pip py3-numpy py3-pillow \
		py3-cryptography py3-cffi py3-orjson py3-aiohttp py3-multidict py3-yarl \
		py3-frozenlist py3-propcache py3-zeroconf \
		portaudio-dev alsa-lib-dev libpulse ffmpeg-dev pkgconf libffi-dev \
		cmake git linux-headers avahi-dev ccache
}

prepare_workdir() {
	rm -rf "$work"
	mkdir -p "$work/alpine" "$work/sd" "$slot" "$out"
}

fetch_alpine_boot_files() {
	say "Alpine $ALPINE_VERSION boot files ($arch)"
	tarball=alpine-rpi-$ALPINE_VERSION-$arch.tar.gz
	url=https://dl-cdn.alpinelinux.org/alpine/v${ALPINE_VERSION%.*}/releases/$arch
	(cd "$work" && curl -fsSL -O "$url/$tarball" -O "$url/$tarball.sha256" && sha256sum -c "$tarball.sha256")
	tar xzf "$work/$tarball" -C "$work/alpine"
}

# Kernel, initramfs, device trees and overlays go in the slot, so the firmware picks them
# up through os_prefix. The GPU firmware and config.txt stay at the top and are not updated.
arrange_boot_files() {
	say "Boot files"
	(
		cd "$work/alpine"
		mv boot overlays ./*.dtb "$slot/"
		# without this file the firmware ignores os_prefix for overlays and shares them
		touch "$slot/overlays/README"
		mv cmdline.txt "$work/cmdline.base"
		rm -rf apks
		mv ./* .alpine-release "$work/sd/"
	)
	printf '\n# the system to boot, written by spi-update\ninclude slot.txt\n' >>"$work/sd/config.txt"
	echo "os_prefix=slots/$version/" >"$work/sd/slot.txt"
}

build_sendspin_bundle() {
	say "Sendspin $SENDSPIN_VERSION"
	python3 -m venv --system-site-packages /opt/spi/venv
	/opt/spi/venv/bin/pip install -q "sendspin==$SENDSPIN_VERSION"
	/opt/spi/venv/bin/sendspin daemon --help >"$work/help.txt" 2>&1 || true
	for flag in --name --settings-dir; do
		grep -q -- "$flag" "$work/help.txt" || die "sendspin daemon has no $flag"
	done
	mkdir "$slot/spi"
	mksquashfs /opt/spi "$slot/spi/sendspin.squashfs" -noappend -quiet
}

# ALSA output and mDNS only: the Pi has no use for the PortAudio, PulseAudio or PipeWire backends,
# the terminal UI or the tests, and leaving them out keeps the binary and its dependencies small.
# CMake fetches sendspin-cpp and its other sources while configuring.
build_sendspin_cli() {
	say "sendspin-cli $SENDSPIN_CLI_VERSION"
	src=$work/sendspin-cli
	git clone -q --depth 1 --branch "$SENDSPIN_CLI_VERSION" https://github.com/Sendspin/sendspin-cpp-cli.git "$src"
	# ccache keeps the objects between builds (CI restores its directory), which turns the
	# slow compile under emulation into a lookup when sendspin-cli has not changed
	cmake -S "$src" -B "$src/build" -DCMAKE_BUILD_TYPE=Release \
		-DCMAKE_C_COMPILER_LAUNCHER=ccache -DCMAKE_CXX_COMPILER_LAUNCHER=ccache \
		-DSENDSPIN_CLI_WITH_PORTAUDIO=OFF -DSENDSPIN_CLI_WITH_PULSE=OFF -DSENDSPIN_CLI_WITH_PIPEWIRE=OFF \
		-DSENDSPIN_CLI_WITH_TUI=OFF -DSENDSPIN_CLI_BUILD_TESTS=OFF >"$work/cmake.log" 2>&1 ||
		{ tail -n 40 "$work/cmake.log"; die "cannot configure sendspin-cli"; }
	grep -q 'audio backends: .*alsa' "$work/cmake.log" || die "sendspin-cli was built without ALSA"
	grep -q 'mDNS: dns_sd' "$work/cmake.log" || die "sendspin-cli was built without mDNS"
	cmake --build "$src/build" -j"$(nproc)" >"$work/cmake-build.log" 2>&1 ||
		{ tail -n 40 "$work/cmake-build.log"; die "cannot build sendspin-cli"; }
	ccache -s | grep -E 'Hits|Misses' || true
	install -D -s -m 755 "$src/build/sendspin-cli" /opt/spi/bin/sendspin-cli
	/opt/spi/bin/sendspin-cli --version
	ls -l /opt/spi/bin/sendspin-cli
	# the packages the Pi needs to run it, which spi.apkovl's world file has to carry
	readelf -d /opt/spi/bin/sendspin-cli | sed -n 's/.*Shared library: \[\(.*\)\]/\1/p'
}

# Works out the package list ($world) and downloads those packages plus their dependencies.
fetch_packages() {
	say "Packages"
	cp -a overlay "$work/overlay"
	# PyAV brings its own ffmpeg where a wheel exists, otherwise use Alpine's
	site=$(/opt/spi/venv/bin/python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
	[ -d "$site/av.libs" ] || echo ffmpeg-libs >>"$work/overlay/etc/apk/world"
	world=$(cat "$work/overlay/etc/apk/world")

	mkdir "$work/fetchroot" "$work/dl"
	apk add -q --root "$work/fetchroot" --initdb
	# shellcheck disable=SC2086
	apk fetch -q --root "$work/fetchroot" --keys-dir /etc/apk/keys \
		--repositories-file /etc/apk/repositories --recursive --output "$work/dl" alpine-base $world
	ls "$work/dl" | sed 's/\.apk$//' >"$work/alpine-packages.txt"
}

# The Pi installs from Alpine's own signed indexes, so each package goes next to
# the index of the repository it came from (main or community).
sort_packages_into_repos() {
	for repo in main community; do
		dir=$slot/apks/$repo
		mkdir -p "$dir/$arch"
		touch "$dir/.boot_repository"
		curl -fsSL -o "$dir/$arch/APKINDEX.tar.gz" "$mirror/$repo/$arch/APKINDEX.tar.gz"
		tar -xzOf "$dir/$arch/APKINDEX.tar.gz" APKINDEX |
			awk '/^P:/ { p = substr($0, 3) } /^V:/ { print p "-" substr($0, 3) ".apk" }' >"$work/$repo.list"
		for f in "$work"/dl/*.apk; do
			if grep -qxF "$(basename "$f")" "$work/$repo.list"; then mv "$f" "$dir/$arch/"; fi
		done
	done
	if ls "$work"/dl/*.apk >/dev/null 2>&1; then
		echo "ERROR: not found in any Alpine index:" >&2
		ls "$work/dl" >&2
		exit 1
	fi
	# A damaged package only shows when the Pi installs it at boot, and then the player never starts.
	for f in "$slot"/apks/*/"$arch"/*.apk; do
		gzip -t "$f" 2>/dev/null || die "damaged package: ${f#"$slot"/}"
	done
}

# spi-release (short, key=value) and spi-packages.txt (every package) record what is in the image.
write_manifest() {
	say "Manifest"
	for f in "$slot"/boot/config-*; do kernel=${f##*/config-}; done
	cat >"$work/overlay/etc/spi-release" <<EOF
spi=$version
sendspin=$SENDSPIN_VERSION
sendspin_cli=${SENDSPIN_CLI_VERSION#v}
alpine=$ALPINE_VERSION
kernel=$kernel
arch=$arch
EOF
	cp "$work/overlay/etc/spi-release" "$slot/spi-release"
	{
		echo "# Alpine packages"
		cat "$work/alpine-packages.txt"
		echo
		echo "# Python packages (Sendspin bundle)"
		/opt/spi/venv/bin/pip freeze --local
		echo
		echo "# C++ player"
		echo "sendspin-cli ${SENDSPIN_CLI_VERSION#v}"
	} >"$slot/spi-packages.txt"
}

write_boot_config() {
	say "Boot configuration"
	tar -C "$work/overlay" --owner=0 --group=0 --numeric-owner -czf "$slot/spi.apkovl.tar.gz" etc usr
	cp spi.conf.example "$work/sd/"
	# Alpine's init only mounts the card if it finds an overlay at the top. An empty one does that,
	# the real one comes from the slot, named on the kernel command line.
	tar -czf "$work/sd/spi.apkovl.tar.gz" --files-from /dev/null
	boot=/media/mmcblk0p1/slots/$version
	printf '%s panic=10 spi_slot=%s modloop=slots/%s/boot/modloop-rpi apkovl=%s/spi.apkovl.tar.gz alpine_repo=%s/apks/main,%s/apks/community\n' \
		"$(cat "$work/cmdline.base")" "$version" "$version" "$boot" "$boot" "$boot" >"$slot/cmdline.txt"
}

check_clean_install() {
	say "Checking that a clean install works"
	apk add --root "$work/sim" --initdb --no-network --no-scripts --keys-dir /etc/apk/keys \
		--repository "$slot/apks/main" --repository "$slot/apks/community" \
		alpine-base $world >"$work/sim.log" 2>&1 || { cat "$work/sim.log"; exit 1; }
	for link in "$work"/overlay/etc/runlevels/*/*; do
		[ -e "$work/sim/etc/init.d/$(basename "$link")" ] ||
			[ -e "$work/overlay/etc/init.d/$(basename "$link")" ] ||
			die "service $(basename "$link") is missing"
	done

	mkdir -p "$work/sim/opt"
	cp -a /opt/spi "$work/sim/opt/"

	if chroot "$work/sim" /opt/spi/venv/bin/python -c 'import sendspin, numpy, av, sounddevice, pulsectl_asyncio' 2>"$work/import.log"; then
		echo "python imports OK in a clean root"
	else
		echo "WARNING: python import check failed:"
		cat "$work/import.log"
	fi

	# Unlike the Python check this one fails the build: it only passes if every library the
	# binary links against is in the package list, and a missing one would not show until a Pi runs it.
	chroot "$work/sim" /opt/spi/bin/sendspin-cli --version >"$work/cli.log" 2>&1 ||
		{ cat "$work/cli.log"; die "sendspin-cli does not run in a clean root, a package is missing from overlay/etc/apk/world"; }
	echo "sendspin-cli runs in a clean root"
}

# What a running player downloads to update itself: the slot as a tar file, and a list of
# every file in it with its checksum. The release job signs that list.
make_update_bundle() {
	say "Update bundle"
	prefix=$out/spi-$version-$arch
	python3 "$updater" make-bundle "$slot" "$prefix-update.tar"
	python3 "$updater" make-manifest "$slot" "$version" "$arch" "$prefix-update.tar" >"$prefix-update.json"
	cp "$slot/spi-release" "$prefix-release.txt"
	cp "$slot/spi-packages.txt" "$prefix-packages.txt"
}

# FAT32 boot partition plus a small ext4 partition for data. The boot partition has room
# for two systems, the one running and the one being installed.
make_disk_image() {
	say "Disk image"
	slot_mb=$(( $(du -sk "$slot" | cut -f1) / 1024 ))
	root_mb=$(( $(du -sk "$work/sd" | cut -f1) / 1024 ))
	mkdir "$work/sd/slots"
	mv "$slot" "$work/sd/slots/$version"
	p1_mb=$(( slot_mb * 2 + root_mb + 96 ))
	p2_mb=64
	p1_start=2048
	p1_sectors=$(( p1_mb * 2048 ))
	p2_start=$(( p1_start + p1_sectors ))
	img=$work/spi-$version-$arch.img
	truncate -s "$(( p1_mb + p2_mb + 2 ))M" "$img"
	sfdisk -q "$img" <<EOF
label: dos
start=$p1_start, size=$p1_sectors, type=c, bootable
start=$p2_start, size=$(( p2_mb * 2048 )), type=83
EOF
	mformat -i "$img@@$(( p1_start * 512 ))" -F -v SPI-BOOT -T "$p1_sectors" ::
	mcopy -s -p -i "$img@@$(( p1_start * 512 ))" "$work"/sd/* "$work/sd/.alpine-release" ::
	mke2fs -F -q -t ext4 -L SPI-DATA -E "offset=$(( p2_start * 512 ))" "$img" "${p2_mb}M"
}

compress_image() {
	say "Compressing"
	xz -T0 -6 "$img"
	mv "$img.xz" "$out/"
	(cd "$out" && sha256sum "spi-$version-$arch.img.xz" >"spi-$version-$arch.img.xz.sha256")
}

main() {
	check_container
	install_build_tools
	prepare_workdir
	fetch_alpine_boot_files
	arrange_boot_files
	build_sendspin_cli
	build_sendspin_bundle
	fetch_packages
	sort_packages_into_repos
	write_manifest
	write_boot_config
	check_clean_install
	make_update_bundle
	make_disk_image
	compress_image
	say "Done: dist/spi-$version-$arch.img.xz"
}

main

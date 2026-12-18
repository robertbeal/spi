"""Checks on the structure of the built image. No emulation needed."""

import hashlib
import json
import os
import subprocess
import tarfile

import pytest

from conftest import ROOT

with open(os.path.join(ROOT, "VERSION")) as f:
    VERSION = f.read().strip()
SLOT = f"slots/{VERSION}/"

# the GPU firmware and settings the Pi starts from, which are not part of an update
TOP_LEVEL_FILES = [
    "config.txt",
    "slot.txt",
    "bootcode.bin",
    "start.elf",
    "fixup.dat",
    ".alpine-release",
    "spi.apkovl.tar.gz",
    "spi.conf.example",
]

# one whole system, which is what an update brings
SLOT_FILES = [
    "cmdline.txt",
    "boot/vmlinuz-rpi",
    "boot/initramfs-rpi",
    "boot/modloop-rpi",
    "spi.apkovl.tar.gz",
    "spi-release",
    "spi-packages.txt",
    "spi/sendspin.squashfs",
    "overlays/README",
    "apks/main/.boot_repository",
    "apks/community/.boot_repository",
]


def test_two_partitions(image):
    boot, data = image.partitions
    assert boot["type"] == "c", "boot partition must be FAT32 (LBA)"
    assert boot.get("bootable") is True
    assert data["type"] == "83", "data partition must be Linux"


def test_labels(image, tmp_path):
    assert image.boot_label() == "SPI-BOOT"
    assert image.data_label(tmp_path) == "SPI-DATA"


@pytest.mark.parametrize("name", TOP_LEVEL_FILES)
def test_top_level_file_present(image, name):
    assert name in image.boot_files()


@pytest.mark.parametrize("name", SLOT_FILES)
def test_slot_file_present(image, name):
    assert SLOT + name in image.boot_files()


def test_the_system_lives_in_one_slot_and_nothing_else_is_versioned_at_the_top(image):
    top = {f for f in image.boot_files() if "/" not in f}
    assert top.isdisjoint({"cmdline.txt", "spi-release", "spi-packages.txt"})
    assert not {f for f in image.boot_files() if f.startswith(("boot/", "apks/", "overlays/", "spi/"))}
    assert not [f for f in top if f.endswith(".dtb")]
    assert {f.split("/")[1] for f in image.boot_files() if f.startswith("slots/") and f != "slots/"} == {VERSION}


def test_device_trees_are_in_the_slot(image):
    assert [f for f in image.boot_files() if f.startswith(SLOT) and f.endswith(".dtb")]


def test_firmware_is_told_which_slot_to_boot(image, tmp_path):
    for name in ("config.txt", "slot.txt"):
        image.read_boot_file(name, str(tmp_path / name))
    config = (tmp_path / "config.txt").read_text().splitlines()
    assert "kernel=boot/vmlinuz-rpi" in config and "initramfs boot/initramfs-rpi" in config
    assert config.index("include slot.txt") > config.index("include usercfg.txt")
    assert (tmp_path / "slot.txt").read_text() == f"os_prefix={SLOT}\n"


def test_kernel_command_line_points_at_the_slot(image, tmp_path):
    image.read_boot_file(SLOT + "cmdline.txt", str(tmp_path / "cmdline.txt"))
    text = (tmp_path / "cmdline.txt").read_text()
    assert "\n" not in text.strip(), "the firmware reads only the first line"
    words = dict(w.split("=", 1) for w in text.split() if "=" in w)
    files = image.boot_files()
    assert words["spi_slot"] == VERSION
    assert words["modloop"] == SLOT + "boot/modloop-rpi" and words["modloop"] in files
    assert words["apkovl"].removeprefix("/media/mmcblk0p1/") in files
    for repo in words["alpine_repo"].split(","):
        assert repo.removeprefix("/media/mmcblk0p1/") + "/.boot_repository" in files
    assert "panic" in words


def test_the_top_level_overlay_is_empty_and_only_makes_alpine_mount_the_card(image, tmp_path):
    image.read_boot_file("spi.apkovl.tar.gz", str(tmp_path / "stub.tar.gz"))
    with tarfile.open(tmp_path / "stub.tar.gz") as tar:
        assert tar.getnames() == []


def test_there_is_room_for_a_second_system(image):
    assert image.boot_free_bytes() > image.boot_used_bytes(SLOT) + (64 << 20)


def test_package_indexes_present(image):
    files = image.boot_files()
    for repo in ("main", "community"):
        assert f"{SLOT}apks/{repo}/{image.arch}/APKINDEX.tar.gz" in files


def test_every_package_is_in_a_repository(image):
    packages = [f for f in image.boot_files() if f.startswith(SLOT + "apks/") and f.endswith(".apk")]
    assert len(packages) > 50
    for p in packages:
        assert p.split("/")[4] == image.arch


def test_every_package_is_intact(image, tmp_path):
    # a damaged package is only noticed when the Pi installs it at boot, and then the player never starts
    packages = [f for f in image.boot_files() if f.startswith(SLOT + "apks/") and f.endswith(".apk")]
    dest = tmp_path / "package.apk"
    for p in packages:
        image.read_boot_file(p, str(dest))
        assert subprocess.run(["gzip", "-t", str(dest)], capture_output=True).returncode == 0, p


def test_no_wifi_secrets_or_user_config_shipped(image):
    files = image.boot_files()
    assert "spi.conf" not in files, "users create spi.conf, the image must not ship one"


@pytest.fixture(scope="module")
def apkovl(image, tmp_path_factory):
    dest = tmp_path_factory.mktemp("ovl") / "spi.apkovl.tar.gz"
    image.read_boot_file(SLOT + "spi.apkovl.tar.gz", str(dest))
    with tarfile.open(dest) as tar:
        yield {m.name: m for m in tar.getmembers()}, tar


def test_apkovl_world_lists_what_we_need(apkovl):
    members, tar = apkovl
    world = tar.extractfile("etc/apk/world").read().decode().split()
    # openssl is not used by anything of ours: the initramfs installs it to check the modloop's
    # signature, so it has to be on the card or the boot reports a package error
    for pkg in ["openssh-server", "openssh-keygen", "chrony", "wpa_supplicant", "python3", "alsa-utils", "avahi", "dbus", "openssl"]:
        assert pkg in world
    # the updater is the only Python left, and it needs nothing but the standard library
    assert not [p for p in world if p.startswith("py3-")]


def test_apkovl_starts_our_services(apkovl):
    members, _ = apkovl
    assert "etc/runlevels/boot/spi-setup" in members
    assert "etc/runlevels/default/spi" in members
    assert "etc/runlevels/default/dbus" in members
    assert "etc/runlevels/default/avahi-daemon" in members
    assert "etc/runlevels/default/spi-update" in members
    assert "etc/runlevels/default/spi-health" in members
    # spi-setup must come before networking and the hostname service
    assert "etc/runlevels/boot/networking" in members


def test_apkovl_scripts_are_executable_and_owned_by_root(apkovl):
    members, _ = apkovl
    for name in [
        "etc/init.d/spi-setup", "etc/init.d/spi", "etc/init.d/spi-update", "etc/init.d/spi-health",
        "usr/local/bin/spi-run", "usr/local/bin/spi-update", "usr/local/bin/spi-migrate",
    ]:
        assert members[name].mode & 0o111, f"{name} is not executable"
        assert members[name].uid == 0 and members[name].gid == 0


def test_apkovl_services_have_a_script(apkovl, image):
    """Every service in a runlevel is either shipped by us or comes from a package in the world."""
    members, _ = apkovl
    ours = {n.rsplit("/", 1)[1] for n in members if n.startswith("etc/init.d/")}
    known_from_packages = {
        "devfs", "dmesg", "mdev", "hwdrivers", "modloop", "modules", "sysctl", "hostname",
        "bootmisc", "syslog", "swclock", "seedrng", "networking", "chronyd", "mount-ro",
        "killprocs", "sshd", "dbus", "avahi-daemon",
    }
    for name in members:
        if name.startswith("etc/runlevels/") and members[name].issym():
            service = name.rsplit("/", 1)[1]
            assert service in ours | known_from_packages, f"unknown service {service}"


def test_player_bundle_contains_the_player_and_no_python_libraries(image, tmp_path):
    bundle = tmp_path / "sendspin.squashfs"
    image.read_boot_file(SLOT + "spi/sendspin.squashfs", str(bundle))
    listing = subprocess.check_output(["unsquashfs", "-l", str(bundle)], text=True)
    assert "squashfs-root/bin/sendspin-cli" in listing
    assert "venv" not in listing
    assert 500_000 < os.path.getsize(bundle) < 10_000_000


def read_release(text):
    return dict(line.split("=", 1) for line in text.splitlines())


def test_release_file_says_what_is_in_the_image(image, tmp_path):
    image.read_boot_file(SLOT + "spi-release", str(tmp_path / "spi-release"))
    info = read_release((tmp_path / "spi-release").read_text())
    with open(os.path.join(ROOT, "VERSION")) as f:
        assert info["spi"] == f.read().strip()
    assert info["arch"] == image.arch
    for key in ["sendspin_cli", "alpine", "kernel"]:
        assert info[key], key
    assert "sendspin" not in info


def test_release_file_is_also_on_the_pi(apkovl, tmp_path, image):
    members, tar = apkovl
    on_the_pi = read_release(tar.extractfile("etc/spi-release").read().decode())
    image.read_boot_file(SLOT + "spi-release", str(tmp_path / "spi-release"))
    assert on_the_pi == read_release((tmp_path / "spi-release").read_text())


def test_package_list(image, tmp_path):
    image.read_boot_file(SLOT + "spi-packages.txt", str(tmp_path / "spi-packages.txt"))
    text = (tmp_path / "spi-packages.txt").read_text()
    assert "# Alpine packages" in text and "# Player" in text
    assert any(line.startswith("python3-3.") for line in text.splitlines())
    assert any(line.startswith("sendspin-cli ") for line in text.splitlines())
    assert not any(line.startswith(("py3-numpy", "sendspin==")) for line in text.splitlines())


@pytest.fixture(scope="module")
def update(image):
    """The update bundle and its manifest, built next to the image."""
    prefix = os.path.join(os.path.dirname(image.source), f"spi-{VERSION}-{image.arch}-update")
    if not os.path.exists(prefix + ".json"):
        pytest.skip("no update bundle next to the image")
    with open(prefix + ".json") as f:
        return json.load(f), prefix + ".tar"


def test_update_manifest_describes_this_release(image, update):
    manifest, _ = update
    assert (manifest["format"], manifest["version"], manifest["arch"]) == (1, VERSION, image.arch)


def test_update_bundle_is_the_slot_in_the_image(image, update):
    manifest, bundle = update
    in_image = {f.removeprefix(SLOT) for f in image.boot_files() if f.startswith(SLOT) and not f.endswith("/")}
    assert set(manifest["files"]) == in_image
    with tarfile.open(bundle) as tar:
        assert set(tar.getnames()) == set(manifest["files"])


def test_update_manifest_checksums_match_the_image(image, update, tmp_path):
    manifest, _ = update
    for name in ("cmdline.txt", "spi-release", "overlays/README", "apks/main/.boot_repository"):
        dest = str(tmp_path / "f")
        image.read_boot_file(SLOT + name, dest)
        with open(dest, "rb") as f:
            assert hashlib.sha256(f.read()).hexdigest() == manifest["files"][name]["sha256"], name


def test_update_manifest_is_signable_by_the_key_in_the_image(apkovl):
    members, tar = apkovl
    line = tar.extractfile("etc/spi/allowed_signers").read().decode()
    assert line.startswith('spi-release namespaces="spi-update" ssh-ed25519 ')

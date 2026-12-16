#!/bin/sh
# Runs the tests against the newest image in dist/, inside an Alpine container so
# nothing needs installing on your machine.
#
#   tests/run.sh                 everything
#   tests/run.sh -k image        only the image structure checks
#   SPI_IMAGE=path/to.img.xz tests/run.sh
set -eu
cd "$(dirname "$0")/.."
ENGINE=${CONTAINER_ENGINE:-$(command -v podman || command -v docker)}

"$ENGINE" run --rm --platform linux/amd64 -e SPI_IMAGE -v "$PWD:/src:z" -w /src \
	docker.io/library/alpine:3.25 sh -c '
	apk add -q python3 py3-pytest py3-pexpect mtools sfdisk e2fsprogs e2fsprogs-extra squashfs-tools xz \
		qemu-system-aarch64 qemu-system-arm shellcheck cpio openssh-keygen
	python3 -m pytest -v tests "$@"
' sh "$@"

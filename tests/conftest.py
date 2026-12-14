"""Shared helpers: find the built image, unpack it once, and read files out of it."""

import glob
import json
import lzma
import os
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SECTOR = 512


class Image:
    def __init__(self, path, arch):
        self.path = path
        self.arch = arch
        table = json.loads(
            subprocess.check_output(["sfdisk", "--json", path], text=True)
        )["partitiontable"]
        self.partitions = table["partitions"]
        self.boot_offset = self.partitions[0]["start"] * SECTOR

    def _mtools(self, *args):
        return subprocess.check_output(
            [args[0], "-i", f"{self.path}@@{self.boot_offset}", *args[1:]],
            text=True,
            env={**os.environ, "MTOOLS_SKIP_CHECK": "1"},
        )

    def boot_files(self):
        """Every file on the boot partition as a set of paths like 'apks/main/.boot_repository'."""
        out = self._mtools("mdir", "-/", "-b", "-a", "::")
        return {line.removeprefix("::/") for line in out.splitlines() if line}

    def read_boot_file(self, name, dest):
        self._mtools("mcopy", "-n", f"::{name}", dest)
        return dest

    def write_boot_file(self, source, name):
        self._mtools("mcopy", "-o", source, f"::{name}")

    def boot_label(self):
        out = self._mtools("minfo", "::")
        for line in out.splitlines():
            if line.startswith("disk label"):
                return line.split("=")[1].strip().strip('"').strip()
        return None

    def data_label(self, tmp_path):
        part = self.partitions[1]
        dest = tmp_path / "data.img"
        with open(self.path, "rb") as src, open(dest, "wb") as dst:
            src.seek(part["start"] * SECTOR)
            dst.write(src.read(part["size"] * SECTOR))
        out = subprocess.check_output(["dumpe2fs", "-h", str(dest)], text=True, stderr=subprocess.DEVNULL)
        for line in out.splitlines():
            if line.startswith("Filesystem volume name"):
                return line.split(":", 1)[1].strip()
        return None


@pytest.fixture(scope="session")
def image(tmp_path_factory):
    source = os.environ.get("SPI_IMAGE")
    if not source:
        found = sorted(glob.glob(os.path.join(ROOT, "dist", "*.img.xz")))
        if not found:
            pytest.skip("no image in dist/ (run build.sh first, or set SPI_IMAGE)")
        source = found[0]
    arch = os.path.basename(source).removesuffix(".img.xz").rsplit("-", 1)[1]
    path = str(tmp_path_factory.mktemp("image") / "spi.img")
    with lzma.open(source) as src, open(path, "wb") as dst:
        shutil.copyfileobj(src, dst)
    return Image(path, arch)

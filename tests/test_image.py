"""Checks on the structure of the built image. No emulation needed."""

import os
import subprocess
import tarfile

import pytest

from conftest import ROOT

REQUIRED_BOOT_FILES = [
    "config.txt",
    "cmdline.txt",
    "boot/vmlinuz-rpi",
    "boot/initramfs-rpi",
    "boot/modloop-rpi",
    "spi.apkovl.tar.gz",
    "spi.conf.example",
    "spi-release",
    "spi-packages.txt",
    "spi/sendspin.squashfs",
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


@pytest.mark.parametrize("name", REQUIRED_BOOT_FILES)
def test_boot_file_present(image, name):
    assert name in image.boot_files()


def test_package_indexes_present(image):
    files = image.boot_files()
    for repo in ("main", "community"):
        assert f"apks/{repo}/{image.arch}/APKINDEX.tar.gz" in files


def test_every_package_is_in_a_repository(image):
    packages = [f for f in image.boot_files() if f.startswith("apks/") and f.endswith(".apk")]
    assert len(packages) > 50
    for p in packages:
        assert p.split("/")[2] == image.arch


def test_no_wifi_secrets_or_user_config_shipped(image):
    files = image.boot_files()
    assert "spi.conf" not in files, "users create spi.conf, the image must not ship one"


@pytest.fixture(scope="module")
def apkovl(image, tmp_path_factory):
    dest = tmp_path_factory.mktemp("ovl") / "spi.apkovl.tar.gz"
    image.read_boot_file("spi.apkovl.tar.gz", str(dest))
    with tarfile.open(dest) as tar:
        yield {m.name: m for m in tar.getmembers()}, tar


def test_apkovl_world_lists_what_we_need(apkovl):
    members, tar = apkovl
    world = tar.extractfile("etc/apk/world").read().decode().split()
    for pkg in ["openssh-server", "chrony", "wpa_supplicant", "python3", "py3-numpy", "alsa-utils"]:
        assert pkg in world


def test_apkovl_starts_our_services(apkovl):
    members, _ = apkovl
    assert "etc/runlevels/boot/spi-setup" in members
    assert "etc/runlevels/default/spi" in members
    # spi-setup must come before networking and the hostname service
    assert "etc/runlevels/boot/networking" in members


def test_apkovl_scripts_are_executable_and_owned_by_root(apkovl):
    members, _ = apkovl
    for name in ["etc/init.d/spi-setup", "etc/init.d/spi", "usr/local/bin/spi-run"]:
        assert members[name].mode & 0o111, f"{name} is not executable"
        assert members[name].uid == 0 and members[name].gid == 0


def test_apkovl_services_have_a_script(apkovl, image):
    """Every service in a runlevel is either shipped by us or comes from a package in the world."""
    members, _ = apkovl
    ours = {n.rsplit("/", 1)[1] for n in members if n.startswith("etc/init.d/")}
    known_from_packages = {
        "devfs", "dmesg", "mdev", "hwdrivers", "modloop", "modules", "sysctl", "hostname",
        "bootmisc", "syslog", "swclock", "seedrng", "networking", "chronyd", "mount-ro",
        "killprocs", "sshd",
    }
    for name in members:
        if name.startswith("etc/runlevels/") and members[name].issym():
            service = name.rsplit("/", 1)[1]
            assert service in ours | known_from_packages, f"unknown service {service}"


def test_sendspin_bundle_contains_the_player(image, tmp_path):
    bundle = tmp_path / "sendspin.squashfs"
    image.read_boot_file("spi/sendspin.squashfs", str(bundle))
    listing = subprocess.check_output(["unsquashfs", "-l", str(bundle)], text=True)
    assert "squashfs-root/venv/bin/sendspin" in listing
    assert "site-packages/sendspin/" in listing
    assert os.path.getsize(bundle) > 10_000_000


def read_release(text):
    return dict(line.split("=", 1) for line in text.splitlines())


def test_release_file_says_what_is_in_the_image(image, tmp_path):
    image.read_boot_file("spi-release", str(tmp_path / "spi-release"))
    info = read_release((tmp_path / "spi-release").read_text())
    with open(os.path.join(ROOT, "VERSION")) as f:
        assert info["spi"] == f.read().strip()
    assert info["arch"] == image.arch
    for key in ["sendspin", "alpine", "kernel"]:
        assert info[key], key


def test_release_file_is_also_on_the_pi(apkovl, tmp_path, image):
    members, tar = apkovl
    on_the_pi = read_release(tar.extractfile("etc/spi-release").read().decode())
    image.read_boot_file("spi-release", str(tmp_path / "spi-release"))
    assert on_the_pi == read_release((tmp_path / "spi-release").read_text())


def test_package_list(image, tmp_path):
    image.read_boot_file("spi-packages.txt", str(tmp_path / "spi-packages.txt"))
    text = (tmp_path / "spi-packages.txt").read_text()
    assert "# Alpine packages" in text and "# Python packages" in text
    assert any(line.startswith("python3-3.") for line in text.splitlines())
    assert any(line.startswith("sendspin==") for line in text.splitlines())

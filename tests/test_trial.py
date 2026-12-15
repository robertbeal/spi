"""A freshly installed version has to prove itself, in the emulated Pi.

Each test boots a copy of the image in which the running slot is marked as a trial of
an older one, as if spi-update had just installed it.

Slow, like test_boot.py. The firmware, and so os_prefix, is not emulated: QEMU is
handed the kernel from the slot directly. What this does check is everything after that.
"""

import shutil

import pytest

import qemu
from test_boot import SPI_CONF
from test_image import SLOT, VERSION

OLD = "0.0.1"
BOOT = "/media/mmcblk0p1"


def start_trial(attempts=None):
    def prepare(image):
        image.make_boot_dir(f"slots/{OLD}")
        image.write_boot_text(f"slots/{OLD}/cmdline.txt", f"spi_slot={OLD}\n")
        image.write_boot_text(f"{SLOT}.trial", f"{OLD}\n")
        if attempts is not None:
            image.write_boot_text(f"{SLOT}.attempts", f"{attempts}\n")

    return prepare


def boot(image, tmp_path_factory, checks=None, **kwargs):
    binary = qemu.MACHINES[image.arch][1]
    if shutil.which(binary) is None:
        pytest.skip(f"{binary} not installed")
    return qemu.VM(image, str(tmp_path_factory.mktemp("vm")), SPI_CONF, checks or {}, **kwargs)


# name: (seconds to keep retrying, command that must succeed in the guest)
COMMIT_CHECKS = {
    "trial_over": (900, f"[ ! -e {BOOT}/{SLOT}.trial ] && [ ! -e {BOOT}/{SLOT}.attempts ]"),
    "old_version_removed": (30, f"[ ! -e {BOOT}/slots/{OLD} ] && ls {BOOT}/slots | grep -qx '{VERSION}'"),
    "still_booting_this_version": (30, f"grep -qx 'os_prefix={SLOT}' {BOOT}/slot.txt"),
    "nothing_marked_bad": (30, f"[ ! -e {BOOT}/bad-versions.txt ]"),
}


@pytest.fixture(scope="module")
def working_version(image, tmp_path_factory):
    vm = boot(image, tmp_path_factory, COMMIT_CHECKS, prepare=start_trial())
    try:
        vm.wait_until_done()
        yield vm
    except Exception:
        print(vm.console()[-6000:])
        raise
    finally:
        vm.close()


@pytest.mark.parametrize("name", COMMIT_CHECKS)
def test_a_version_that_works_is_kept(working_version, name):
    results = working_version.results()
    assert name in results, f"check {name} never reported"
    passed, detail = results[name]
    assert passed, f"{name} failed in the guest: {detail}"


def test_a_version_that_keeps_failing_to_boot_is_given_up_on(image, tmp_path_factory):
    vm = boot(image, tmp_path_factory, prepare=start_trial(attempts=3), no_reboot=True)
    try:
        vm.wait_until_it_reboots()
        log = vm.console()
    except Exception:
        print(vm.console()[-6000:])
        raise
    finally:
        vm.close()

    card = type(image)(vm.disk, image.arch)
    files = card.boot_files()
    work = tmp_path_factory.mktemp("card")

    def read(name):
        return open(card.read_boot_file(name, str(work / "f"))).read()

    assert read("slot.txt") == f"os_prefix=slots/{OLD}/\n", log[-3000:]
    assert read("bad-versions.txt").split() == [VERSION]
    assert not [f for f in files if f.startswith(SLOT)], "the failed version should be gone"

"""Boots the real image in QEMU (an emulated Raspberry Pi) and checks what comes up.

Slow: a boot takes several minutes because the CPU is emulated. The checks run
inside the guest (see qemu.py) and are reported back one by one.
"""

import shutil

import pytest

import qemu

PLAYER_NAME = "Test Player"
SSID = 'My "Home" Net'
SSH_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAItestkeytestkeytestkeytestkeytestkeytestkey tester@spi"

SPI_CONF = f"""\
name={PLAYER_NAME}
wifi_ssid={SSID}
wifi_password=correct horse battery
wifi_country=GB
ssh_key={SSH_KEY}
auto_update=notify
auto_update_level=minor
"""

WIFI = "/etc/wpa_supplicant/spi.conf"

# name: (seconds to keep retrying, shell command that must succeed in the guest)
CHECKS = {
    "hostname": (10, "hostname | grep -q '^spi-'"),
    "player_mounted": (10, "mount | grep -q ' /opt/spi type squashfs'"),
    "data_partition_mounted": (10, "mount | grep -q ' /var/lib/spi type ext4'"),
    "wifi_config": (10, (
        f"grep -q 'ssid={SSID.encode().hex()}' {WIFI} && grep -q 'country=GB' {WIFI} && "
        f"grep -q 'psk=' {WIFI} && ! grep -q 'correct horse' {WIFI} && grep -q wlan0 /etc/network/interfaces"
    )),
    "ssh_key_installed": (10, f"grep -qF '{SSH_KEY}' /root/.ssh/authorized_keys"),
    "ssh_password_login_off": (10, "grep -q 'PasswordAuthentication no' /etc/ssh/sshd_config.d/10-spi.conf"),
    "sshd_running": (180, "pgrep -x sshd"),
    "sendspin_cli_runs": (300, "/opt/spi/bin/sendspin-cli --version | grep -q '^sendspin-cli '"),
    "sendspin_cli_linked_into_usr_local_bin": (10, "[ \"$(readlink /usr/local/bin/sendspin-cli)\" = /opt/spi/bin/sendspin-cli ]"),
    "dbus_and_avahi_running": (180, "rc-service dbus status && rc-service avahi-daemon status"),
    "sendspin_running": (300, "pgrep -x sendspin-cli"),
    "player_from_the_slot": (10, (
        "slot=$(tr ' ' '\\n' </proc/cmdline | sed -n 's/^spi_slot=//p') && [ -n \"$slot\" ] && "
        "losetup -a | grep -q \"/slots/$slot/spi/sendspin.squashfs\""
    )),
    "modloop_from_the_slot": (10, "losetup -a | grep -q '/slots/.*/boot/modloop-rpi'"),
    "update_settings_written": (10, "[ \"$(cat /run/spi/auto_update)\" = notify ] && [ \"$(cat /run/spi/auto_update_level)\" = minor ]"),
    "updater_runs": (60, "/usr/local/bin/spi-update status | grep -q 'auto_update=notify auto_update_level=minor'"),
    "updater_can_verify_signatures": (10, "grep -q ssh-ed25519 /etc/spi/allowed_signers && command -v ssh-keygen"),
    "update_services_running": (120, "rc-service spi-update status && rc-service spi-health status | grep -q started"),
    "player_settings": (10, (
        f"grep -qx 'name = {PLAYER_NAME}' /etc/sendspin-cli.conf && "
        "grep -qx 'state-dir = /var/lib/spi/sendspin-cli' /etc/sendspin-cli.conf && "
        "grep -qx 'allow-unpaired = true' /etc/sendspin-cli.conf"
    )),
    "player_can_be_asked_for_its_status": (60, "/usr/local/bin/sendspin-cli status | grep -q 'Test Player'"),
}


@pytest.fixture(scope="module")
def vm(image, tmp_path_factory):
    binary = qemu.MACHINES[image.arch][1]
    if shutil.which(binary) is None:
        pytest.skip(f"{binary} not installed")
    machine = qemu.VM(image, str(tmp_path_factory.mktemp("vm")), SPI_CONF, CHECKS)
    try:
        machine.wait_until_done()
        yield machine
    except Exception:
        print(machine.console()[-6000:])
        raise
    finally:
        machine.close()


def test_packages_installed_without_errors(vm):
    log = vm.console()
    assert "Installing packages to root filesystem: ok" in log
    assert "completed with errors" not in log
    assert "ERROR:" not in log, [line for line in log.splitlines() if "ERROR:" in line]


@pytest.mark.parametrize("name", CHECKS)
def test_guest_check(vm, name):
    results = vm.results()
    assert name in results, f"check {name} never reported"
    passed, detail = results[name]
    assert passed, f"{name} failed in the guest: {detail}"

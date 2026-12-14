"""Boots the real image in QEMU (an emulated Raspberry Pi) and checks what comes up.

Slow: a boot takes a few minutes because the CPU is emulated.
"""

import shutil
import time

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
"""


@pytest.fixture(scope="module")
def vm(image, tmp_path_factory):
    machine = qemu.MACHINES[image.arch]
    if shutil.which(machine[1]) is None:
        pytest.skip(f"{machine[1]} not installed")
    machine = qemu.VM(image, str(tmp_path_factory.mktemp("vm")), SPI_CONF)
    try:
        machine.wait_for_shell()
        # No network or sound card in the VM: give the spi service the two things it waits for.
        machine.run("ip addr add 10.99.0.1/24 dev lo; modprobe snd-dummy 2>&1 | tail -1")
        yield machine
    finally:
        machine.close()


def sh(vm, cmd, ok=True):
    code, out = vm.run(cmd)
    if ok:
        assert code == 0, f"`{cmd}` exited {code}:\n{out}"
    return out


def wait_for(vm, cmd, seconds=180):
    """Poll a command until it succeeds."""
    end = time.time() + seconds
    while time.time() < end:
        code, out = vm.run(cmd)
        if code == 0:
            return out
        time.sleep(3)
    raise AssertionError(f"`{cmd}` never succeeded\n{vm.console()[-3000:]}")


def test_packages_installed_without_errors(vm):
    log = vm.console()
    assert "Installing packages to root filesystem: ok" in log
    assert "completed with errors" not in log
    assert "ERROR:" not in log, [l for l in log.splitlines() if "ERROR:" in l]


def test_hostname(vm):
    assert sh(vm, "hostname").startswith("spi-")


def test_sendspin_bundle_is_mounted(vm):
    assert "squashfs" in sh(vm, "mount | grep ' /opt/spi '")


def test_data_partition_is_mounted(vm):
    assert "ext4" in sh(vm, "mount | grep ' /var/lib/spi '")


def test_player_name(vm):
    assert sh(vm, "cat /run/spi/name") == PLAYER_NAME


def test_wifi_config(vm):
    conf = sh(vm, "cat /etc/wpa_supplicant/spi.conf")
    assert f"ssid={SSID.encode().hex()}" in conf
    assert "country=GB" in conf
    assert "psk=" in conf
    assert "correct horse" not in conf
    assert "wlan0" in sh(vm, "cat /etc/network/interfaces")


def test_ssh_is_enabled_for_the_key(vm):
    assert SSH_KEY in sh(vm, "cat /root/.ssh/authorized_keys")
    assert "PasswordAuthentication no" in sh(vm, "cat /etc/ssh/sshd_config.d/10-spi.conf")
    wait_for(vm, "pgrep -x sshd")


def test_python_environment_imports(vm):
    sh(vm, "/opt/spi/venv/bin/python -c 'import sendspin, numpy, av, sounddevice, pulsectl_asyncio'")


def test_sendspin_daemon_runs_with_our_settings(vm):
    wait_for(vm, "pgrep -f 'sendspin daemon'")
    time.sleep(10)  # still running after the first seconds, so it did not crash on start
    args = sh(vm, "tr '\\0' ' ' </proc/$(pgrep -f 'sendspin daemon' | head -n 1)/cmdline")
    assert f"--name {PLAYER_NAME}" in args
    assert "--settings-dir /var/lib/spi/sendspin" in args

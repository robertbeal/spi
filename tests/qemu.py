"""Boots the image in QEMU's emulated Raspberry Pi and collects check results from it.

QEMU's serial port never becomes a working terminal for this kernel, so there is no
interactive shell. Instead the guest runs a script of checks and writes one result
line per check to the kernel log (/dev/kmsg), which does reach the console.

Test-only changes, all made to a *copy* of the image:

1. Alpine's initramfs init runs with no stdin/stdout in QEMU, so every apk package
   script fails with "fchdir: Not a directory" (Alpine's own untouched Pi image fails
   the same way). We insert one line into init that points its streams at /dev/null
   and /dev/kmsg.
2. The apkovl gets an inittab that also runs the check script, and the script itself.
"""

import io
import os
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile

import pexpect

# machine, qemu binary, kernel, device tree (kernel and device tree sit in the active slot)
MACHINES = {
    "aarch64": ("raspi3b", "qemu-system-aarch64", "boot/vmlinuz-rpi", "bcm2710-rpi-3-b.dtb"),
    "armv7": ("raspi2b", "qemu-system-arm", "boot/vmlinuz-rpi", "bcm2709-rpi-2-b.dtb"),
}

KMSG_LINE = "[ -c /dev/kmsg ] || $MOCK mknod -m 660 /dev/kmsg c 1 11\n"

TEST_INITTAB = """\
::sysinit:/sbin/openrc sysinit
::sysinit:/sbin/openrc boot
::once:/sbin/openrc default
::once:/bin/sh /etc/spi-test.sh
::ctrlaltdel:/sbin/reboot
::shutdown:/sbin/openrc shutdown
"""

# printk.devkmsg=on: without it the kernel rate-limits the lines the guest writes.
TEST_CMDLINE = (
    "earlycon=pl011,0x3f201000 console=ttyS1,115200 console=ttyAMA0,115200 printk.devkmsg=on"
)

GUEST_HEADER = """\
# OpenRC's dmesg service drops the console log level to 1 during boot, which hides /dev/kmsg lines.
dmesg -n 5
say() { echo "SPITEST $*" >/dev/kmsg; }
# check NAME SECONDS COMMAND: retry COMMAND every 3s until it succeeds or time runs out
check() {
	name=$1; secs=$2; cmd=$3; waited=0
	while :; do
		if out=$(sh -c "$cmd" 2>&1); then say "$name PASS"; return; fi
		waited=$((waited + 3))
		[ "$waited" -ge "$secs" ] && break
		sleep 3
	done
	say "$name FAIL $(echo "$out" | tr '\\n' ' ' | cut -c1-300)"
}
# The spi service waits for an address and a sound card; the VM has neither.
ip addr add 10.99.0.1/24 dev lo
modprobe snd-dummy
say STARTED
"""


def _sh(cmd):
    subprocess.run(cmd, shell=True, check=True)


def active_slot(image):
    """The slot directory the firmware would boot, e.g. 'slots/0.3.0/'."""
    with tempfile.TemporaryDirectory() as tmp:
        text = open(image.read_boot_file("slot.txt", os.path.join(tmp, "slot.txt"))).read()
    match = re.search(r"^os_prefix=(\S+)$", text, re.M)
    assert match, f"no os_prefix in slot.txt: {text!r}"
    return match.group(1)


def test_cmdline(slot_cmdline):
    """The slot's own cmdline.txt, with the console set up for QEMU instead of a screen."""
    words = [w for w in slot_cmdline.split() if w != "quiet" and not w.startswith("console=")]
    return " ".join(words + [TEST_CMDLINE])


def patch_initramfs(src, dest, workdir):
    root = os.path.join(workdir, "initramfs-root")
    os.makedirs(root)
    _sh(f"gunzip -c '{src}' | (cd '{root}' && cpio -id 2>/dev/null)")
    init_path = os.path.join(root, "init")
    text = open(init_path).read()
    assert KMSG_LINE in text, "Alpine changed its init script, update KMSG_LINE in tests/qemu.py"
    open(init_path, "w").write(text.replace(KMSG_LINE, KMSG_LINE + "exec </dev/null >/dev/kmsg 2>&1\n"))
    _sh(f"cd '{root}' && find . | cpio -o -H newc 2>/dev/null | gzip -1 > '{dest}'")


def with_test_files(apkovl_in, apkovl_out, script):
    def add(tar, name, text, mode):
        data = text.encode()
        info = tarfile.TarInfo(name)
        info.size, info.mode, info.uid, info.gid = len(data), mode, 0, 0
        tar.addfile(info, io.BytesIO(data))

    with tarfile.open(apkovl_in) as src, tarfile.open(apkovl_out, "w:gz") as dst:
        for member in src.getmembers():
            dst.addfile(member, src.extractfile(member) if member.isfile() else None)
        add(dst, "etc/inittab", TEST_INITTAB, 0o644)
        add(dst, "etc/spi-test.sh", script, 0o755)


def guest_script(checks):
    lines = [GUEST_HEADER]
    for name, (seconds, command) in checks.items():
        lines.append(f"check {name} {seconds} {shlex.quote(command)}\n")
    lines.append("say DONE\n")
    return "".join(lines)


class VM:
    def __init__(self, image, workdir, spi_conf, checks, prepare=None, no_reboot=False):
        machine, binary, kernel, dtb = MACHINES[image.arch]
        self.log_path = os.path.join(workdir, "console.log")

        disk = os.path.join(workdir, "disk.img")
        shutil.copyfile(image.path, disk)
        size = os.path.getsize(disk)
        os.truncate(disk, 1 << (size - 1).bit_length())  # QEMU wants a power-of-2 SD card size
        self.disk = disk

        copy = type(image)(disk, image.arch)
        slot = self.slot = active_slot(copy)
        if prepare:
            prepare(copy)
        files = {n: os.path.join(workdir, os.path.basename(n)) for n in (kernel, "boot/initramfs-rpi", dtb)}
        for name, dest in files.items():
            copy.read_boot_file(slot + name, dest)
        patch_initramfs(files["boot/initramfs-rpi"], os.path.join(workdir, "initramfs"), workdir)
        slot_cmdline = open(copy.read_boot_file(slot + "cmdline.txt", os.path.join(workdir, "cmdline.txt"))).read()

        original = copy.read_boot_file(slot + "spi.apkovl.tar.gz", os.path.join(workdir, "orig.apkovl.tar.gz"))
        patched = os.path.join(workdir, "spi.apkovl.tar.gz")
        with_test_files(original, patched, guest_script(checks))
        conf = os.path.join(workdir, "spi.conf")
        open(conf, "w").write(spi_conf)
        copy.write_boot_file(patched, slot + "spi.apkovl.tar.gz")
        copy.write_boot_file(conf, "spi.conf")

        cmd = [
            binary, "-M", machine, "-m", "1G", "-smp", "4",
            "-kernel", files[kernel], "-initrd", os.path.join(workdir, "initramfs"),
            "-dtb", files[dtb], "-drive", f"file={disk},format=raw,if=sd",
            "-append", test_cmdline(slot_cmdline), "-display", "none", "-monitor", "none", "-serial", "stdio",
        ]
        if no_reboot:
            cmd.append("-no-reboot")
        self.log = open(self.log_path, "wb")
        self.child = pexpect.spawn(cmd[0], cmd[1:], timeout=900)
        self.child.logfile_read = self.log

    def wait_until_it_reboots(self, timeout=900):
        """With -no-reboot QEMU exits when the guest reboots."""
        self.child.expect(pexpect.EOF, timeout=timeout)

    def wait_until_done(self, timeout=900):
        self.child.expect(r"SPITEST DONE", timeout=timeout)

    def results(self):
        """{check name: (passed, detail)} from the lines the guest wrote."""
        found = re.findall(r"SPITEST (\w+) (PASS|FAIL)([^\r\n]*)", self.console())
        return {name: (state == "PASS", detail.strip()) for name, state, detail in found}

    def console(self):
        self.log.flush()
        return open(self.log_path, errors="replace").read()

    def close(self):
        self.child.terminate(force=True)
        self.log.close()

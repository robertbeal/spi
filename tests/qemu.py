"""Boots the image in QEMU's emulated Raspberry Pi and gives tests a root shell on it.

Two things differ from a real Pi, and both are test-only changes to a *copy* of the image:

1. QEMU's serial port is not ready when the kernel starts Alpine's initramfs, so
   init runs with no stdin/stdout. apk then reuses file descriptor 0 and every
   package script fails with "fchdir: Not a directory" (Alpine's own untouched Pi
   image fails the same way in QEMU). We insert one line into init that points its
   standard streams at /dev/null and /dev/kmsg.
2. Images have no login (root is locked), so the test apkovl gets an inittab that
   also starts a root shell on the serial port.
"""

import io
import os
import re
import shutil
import subprocess
import tarfile
import uuid

import pexpect

# machine, qemu binary, kernel, device tree
MACHINES = {
    "aarch64": ("raspi3b", "qemu-system-aarch64", "boot/vmlinuz-rpi", "bcm2710-rpi-3-b.dtb"),
    "armv7": ("raspi2b", "qemu-system-arm", "boot/vmlinuz-rpi", "bcm2709-rpi-2-b.dtb"),
}

KMSG_LINE = "[ -c /dev/kmsg ] || $MOCK mknod -m 660 /dev/kmsg c 1 11\n"

TEST_INITTAB = """\
::sysinit:/sbin/openrc sysinit
::sysinit:/sbin/openrc boot
::once:/sbin/openrc default
ttyAMA0::respawn:/bin/sh
::ctrlaltdel:/sbin/reboot
::shutdown:/sbin/openrc shutdown
"""

CMDLINE = (
    "earlycon=pl011,0x3f201000 console=ttyS1,115200 console=ttyAMA0,115200 "
    "modules=loop,squashfs,sd-mod,usb-storage"
)


def _sh(cmd, **kw):
    return subprocess.run(cmd, shell=True, check=True, **kw)


def patch_initramfs(src, dest, workdir):
    root = os.path.join(workdir, "initramfs-root")
    os.makedirs(root)
    _sh(f"gunzip -c '{src}' | (cd '{root}' && cpio -id 2>/dev/null)")
    init_path = os.path.join(root, "init")
    text = open(init_path).read()
    assert KMSG_LINE in text, "Alpine changed its init script, update KMSG_LINE in tests/qemu.py"
    open(init_path, "w").write(text.replace(KMSG_LINE, KMSG_LINE + "exec </dev/null >/dev/kmsg 2>&1\n"))
    _sh(f"cd '{root}' && find . | cpio -o -H newc 2>/dev/null | gzip -1 > '{dest}'")


def with_test_inittab(apkovl_in, apkovl_out):
    with tarfile.open(apkovl_in) as src, tarfile.open(apkovl_out, "w:gz") as dst:
        for member in src.getmembers():
            dst.addfile(member, src.extractfile(member) if member.isfile() else None)
        data = TEST_INITTAB.encode()
        info = tarfile.TarInfo("etc/inittab")
        info.size, info.mode, info.uid, info.gid = len(data), 0o644, 0, 0
        dst.addfile(info, io.BytesIO(data))


class VM:
    def __init__(self, image, workdir, spi_conf):
        machine, binary, kernel, dtb = MACHINES[image.arch]
        self.image = image
        self.workdir = workdir
        self.log_path = os.path.join(workdir, "console.log")

        disk = os.path.join(workdir, "disk.img")
        shutil.copyfile(image.path, disk)
        size = os.path.getsize(disk)
        padded = 1 << (size - 1).bit_length()  # QEMU wants an SD card size that is a power of 2
        os.truncate(disk, padded)

        copy = type(image)(disk, image.arch)
        files = {name: os.path.join(workdir, os.path.basename(name)) for name in (kernel, "boot/initramfs-rpi", dtb)}
        for name, dest in files.items():
            copy.read_boot_file(name, dest)

        patch_initramfs(files["boot/initramfs-rpi"], os.path.join(workdir, "initramfs"), workdir)

        ovl_in = copy.read_boot_file("spi.apkovl.tar.gz", os.path.join(workdir, "orig.apkovl.tar.gz"))
        ovl_out = os.path.join(workdir, "spi.apkovl.tar.gz")
        with_test_inittab(ovl_in, ovl_out)
        conf = os.path.join(workdir, "spi.conf")
        open(conf, "w").write(spi_conf)
        copy.write_boot_file(ovl_out, "spi.apkovl.tar.gz")
        copy.write_boot_file(conf, "spi.conf")

        cmd = [
            binary, "-M", machine, "-m", "1G", "-smp", "4",
            "-kernel", files[kernel], "-initrd", os.path.join(workdir, "initramfs"),
            "-dtb", files[dtb], "-drive", f"file={disk},format=raw,if=sd",
            "-append", CMDLINE, "-display", "none", "-monitor", "none", "-serial", "stdio",
        ]
        self.log = open(self.log_path, "wb")
        self.child = pexpect.spawn(cmd[0], cmd[1:], timeout=600)
        self.child.logfile_read = self.log

    def wait_for_shell(self, timeout=600):
        end = self.child.timeout
        self.child.timeout = timeout
        marker = "READY_" + uuid.uuid4().hex[:6]
        try:
            for _ in range(60):
                self.child.sendline(f"echo {marker}_$((6*7))")
                if self.child.expect([f"{marker}_42", pexpect.TIMEOUT], timeout=timeout / 60) == 0:
                    return
            raise AssertionError("no shell on the serial console\n" + self.console()[-3000:])
        finally:
            self.child.timeout = end

    def run(self, cmd, timeout=60):
        """Run a command in the guest, return (exit code, output)."""
        token = uuid.uuid4().hex[:8]
        self.child.sendline(f"{cmd}; echo {token}_$?")
        self.child.expect(rf"{token}_(\d+)\r?\n", timeout=timeout)
        code = int(self.child.match.group(1))
        out = self.child.before.decode(errors="replace")
        # drop the echoed command line, keep the output
        out = out.split("\n", 1)[1] if "\n" in out else ""
        return code, re.sub(r"\r", "", out).strip()

    def console(self):
        self.log.flush()
        return open(self.log_path, errors="replace").read()

    def close(self):
        self.child.terminate(force=True)
        self.log.close()

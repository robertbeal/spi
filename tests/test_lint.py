"""Static checks on the shell scripts."""

import os
import shutil
import subprocess

import pytest

from conftest import ROOT

pytestmark = pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck not installed")

SCRIPTS = ["build.sh", "overlay/usr/local/bin/spi-run"]
# OpenRC scripts use variables openrc-run defines for them, which shellcheck can't see.
OPENRC = [
    "overlay/etc/init.d/spi",
    "overlay/etc/init.d/spi-setup",
    "overlay/etc/init.d/spi-update",
    "overlay/etc/init.d/spi-health",
]


def shellcheck(*files, exclude=""):
    cmd = ["shellcheck", "-S", "warning", "-s", "sh"]
    if exclude:
        cmd += ["-e", exclude]
    result = subprocess.run(
        [*cmd, *[os.path.join(ROOT, f) for f in files]], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout


def test_scripts():
    shellcheck(*SCRIPTS)


def test_openrc_scripts():
    shellcheck(*OPENRC, exclude="SC2034,SC2154,SC3043")

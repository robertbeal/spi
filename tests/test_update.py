"""The updater, run against a made-up GitHub release and a made-up boot partition. Fast, no emulation."""

import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import tarfile

import pytest

from conftest import ROOT

SCRIPT = os.path.join(ROOT, "overlay/usr/local/bin/spi-update")


def load():
    loader = importlib.machinery.SourceFileLoader("spi_update", SCRIPT)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("spi_update", loader))
    loader.exec_module(module)
    return module


spi = load()


def ssh_keygen(*args):
    subprocess.run(["ssh-keygen", "-q", *args], check=True, capture_output=True)


def sign(key, path):
    ssh_keygen("-Y", "sign", "-f", key, "-n", "spi-update", path)


class World:
    """A boot partition running 0.2.0, and a 'GitHub' holding releases that can be installed."""

    def __init__(self, tmp, monkeypatch):
        self.tmp = tmp
        self.boot = tmp / "boot"
        self.github = tmp / "github"
        self.keys = tmp / "keys"
        self.run = tmp / "run"
        for d in (self.boot, self.github, self.keys, self.run):
            d.mkdir()
        self.key = str(self.keys / "good")
        ssh_keygen("-t", "ed25519", "-N", "", "-C", "test", "-f", self.key)
        self.allowed = self.keys / "allowed_signers"
        self.allowed.write_text(f'spi-release namespaces="spi-update" {open(self.key + ".pub").read().rsplit(" ", 1)[0]}\n')

        self.make_slot_on_card("0.2.0")
        (self.boot / "slot.txt").write_text("os_prefix=slots/0.2.0/\n")
        (tmp / "spi-release").write_text("spi=0.2.0\narch=aarch64\n")
        (tmp / "cmdline").write_text("quiet spi_slot=0.2.0 panic=10\n")
        (self.tmp / "asound").mkdir()
        self.reboots = tmp / "rebooted"
        self.releases = []

        for name, value in {
            "SPI_BOOT": self.boot,
            "SPI_RELEASES_URL": (self.github / "releases.json").as_uri(),
            "SPI_ALLOWED_SIGNERS": self.allowed,
            "SPI_RUN_DIR": self.run,
            "SPI_RELEASE_FILE": tmp / "spi-release",
            "SPI_CMDLINE": tmp / "cmdline",
            "SPI_REBOOT": f"touch {self.reboots}",
            "SPI_UPDATE_LOG": tmp / "update.log",
            "SPI_SOUND_DIR": tmp / "asound",
            "SPI_IDLE_INTERVAL": "0",
            "SPI_IDLE_POLLS": "5",
        }.items():
            monkeypatch.setenv(name, str(value))
        self.publish_index()

    def make_slot_on_card(self, version):
        slot = self.boot / "slots" / version
        (slot / "boot").mkdir(parents=True)
        (slot / "boot" / "vmlinuz-rpi").write_text(f"kernel {version}")
        (slot / "cmdline.txt").write_text(f"spi_slot={version}\n")

    def release(self, version, files=None, signer=None, arch="aarch64", **extra):
        """Build release `version` and add it to the fake GitHub. Returns the directory with its assets."""
        src = self.tmp / f"src-{version}-{arch}"
        shutil.rmtree(src, ignore_errors=True)
        (src / "boot").mkdir(parents=True)
        (src / "overlays").mkdir()
        (src / "boot" / "vmlinuz-rpi").write_text(f"kernel {version}")
        (src / "overlays" / "README").write_text("")
        (src / "spi-release").write_text(f"spi={version}\n")
        (src / "cmdline.txt").write_text(f"spi_slot={version}\n")
        for name, content in (files or {}).items():
            (src / name).parent.mkdir(parents=True, exist_ok=True)
            (src / name).write_text(content)
        assets = self.github / f"{version}-{arch}"
        shutil.rmtree(assets, ignore_errors=True)
        assets.mkdir(parents=True)
        prefix = assets / f"spi-{version}-{arch}-update"
        spi.make_bundle(str(src), f"{prefix}.tar")
        manifest = spi.make_manifest(str(src), version, arch, f"{prefix}.tar")
        open(f"{prefix}.json", "w").write(json.dumps(manifest))
        sign(signer or self.key, f"{prefix}.json")
        self.releases.append(
            {
                "tag_name": f"v{version}",
                "assets": [{"name": p.name, "browser_download_url": p.as_uri()} for p in sorted(assets.iterdir())],
                **extra,
            }
        )
        self.publish_index()
        return assets

    def publish_index(self):
        (self.github / "releases.json").write_text(json.dumps(self.releases))

    def set_audio(self, playing):
        status = self.tmp / "asound" / "card0" / "pcm0p" / "sub0" / "status"
        status.parent.mkdir(parents=True, exist_ok=True)
        status.write_text("state: RUNNING\n" if playing else "closed\n")

    def settings(self, mode="on", level="major"):
        (self.run / "auto_update").write_text(mode + "\n")
        (self.run / "auto_update_level").write_text(level + "\n")

    @property
    def active(self):
        return (self.boot / "slot.txt").read_text().strip()

    def slots(self):
        return sorted(p.name for p in (self.boot / "slots").iterdir())

    def spi_update(self, *args):
        return spi.main(["spi-update", *args])

    @property
    def rebooted(self):
        return self.reboots.exists()


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


# --- versions and policy ------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [("0.3.0", (0, 3, 0)), ("v1.12.3", (1, 12, 3)), ("1.0", None), ("1.0.0-rc1", None), ("", None)],
)
def test_parse_version(text, expected):
    assert spi.parse_version(text) == expected


@pytest.mark.parametrize(
    "candidate,level,allowed",
    [
        ((1, 2, 4), "patch", True),
        ((1, 3, 0), "patch", False),
        ((2, 0, 0), "patch", False),
        ((1, 3, 0), "minor", True),
        ((2, 0, 0), "minor", False),
        ((2, 0, 0), "major", True),
        ((1, 2, 3), "major", False),
        ((1, 2, 2), "major", False),
    ],
)
def test_levels(candidate, level, allowed):
    assert spi.allowed_by_level((1, 2, 3), candidate, level) is allowed


def test_picks_the_newest_allowed_release(world):
    for v in ("0.2.1", "0.3.0", "0.3.1", "1.0.0"):
        world.release(v)
    releases = json.loads((world.github / "releases.json").read_text())
    assert spi.pick_release(releases, (0, 2, 0), "aarch64", "major")["version"] == "1.0.0"
    assert spi.pick_release(releases, (0, 2, 0), "aarch64", "minor")["version"] == "0.3.1"
    assert spi.pick_release(releases, (0, 2, 0), "aarch64", "patch")["version"] == "0.2.1"
    assert spi.pick_release(releases, (0, 2, 0), "aarch64", "major", skip={"1.0.0"})["version"] == "0.3.1"
    assert spi.pick_release(releases, (1, 0, 0), "aarch64", "major") is None


def test_ignores_drafts_prereleases_other_boards_and_releases_without_an_update(world):
    world.release("0.3.0", draft=True)
    world.release("0.3.1", prerelease=True)
    world.release("0.3.2", arch="armv7")
    world.release("0.3.3")
    releases = json.loads((world.github / "releases.json").read_text())
    releases[-1]["assets"] = [a for a in releases[-1]["assets"] if not a["name"].endswith(".sig")]
    assert spi.pick_release(releases, (0, 2, 0), "aarch64", "major") is None


# --- installing ---------------------------------------------------------------------


def test_install(world):
    world.release("0.3.0", files={"spi/sendspin.squashfs": "bundle"})
    assert world.spi_update("install") == 0
    assert world.active == "os_prefix=slots/0.3.0/"
    assert world.slots() == ["0.2.0", "0.3.0"], "the old system stays until the new one has proven itself"
    new = world.boot / "slots" / "0.3.0"
    assert (new / "boot" / "vmlinuz-rpi").read_text() == "kernel 0.3.0"
    assert (new / "spi" / "sendspin.squashfs").read_text() == "bundle"
    assert (new / ".trial").read_text().strip() == "0.2.0"
    assert (world.boot / "slots" / "0.2.0" / "boot" / "vmlinuz-rpi").read_text() == "kernel 0.2.0"
    assert world.rebooted


def test_nothing_to_install_when_up_to_date(world):
    world.release("0.2.0")
    assert world.spi_update("install") == 0
    assert world.active == "os_prefix=slots/0.2.0/" and not world.rebooted


def untouched(world):
    assert world.active == "os_prefix=slots/0.2.0/"
    assert world.slots() == ["0.2.0"]
    assert not world.rebooted


def test_rejects_a_release_signed_with_another_key(world):
    ssh_keygen("-t", "ed25519", "-N", "", "-C", "evil", "-f", str(world.keys / "evil"))
    world.release("0.3.0", signer=str(world.keys / "evil"))
    assert world.spi_update("install") == 1
    untouched(world)


def test_rejects_a_signature_for_another_purpose(world):
    assets = world.release("0.3.0")
    manifest = assets / "spi-0.3.0-aarch64-update.json"
    os.remove(f"{manifest}.sig")
    subprocess.run(
        ["ssh-keygen", "-Y", "sign", "-f", world.key, "-n", "something-else", str(manifest)], check=True, capture_output=True
    )
    assert world.spi_update("install") == 1
    untouched(world)


def test_rejects_a_changed_manifest(world):
    assets = world.release("0.3.0")
    manifest = assets / "spi-0.3.0-aarch64-update.json"
    manifest.write_text(manifest.read_text().replace("0.3.0", "0.3.1", 1) + " ")
    assert world.spi_update("install") == 1
    untouched(world)


def rewrite_bundle(assets, version, change):
    """Open the bundle, let `change(tar_in, tar_out)` rebuild it. The signed manifest stays as it was."""
    path = assets / f"spi-{version}-aarch64-update.tar"
    old = assets / "old.tar"
    os.rename(path, old)
    with tarfile.open(old) as src, tarfile.open(path, "w") as dst:
        change(src, dst)


def test_rejects_a_changed_file(world):
    assets = world.release("0.3.0")

    def change(src, dst):
        for m in src:
            data = src.extractfile(m)
            if m.name == "boot/vmlinuz-rpi":
                import io

                payload = b"tampered!!"
                m.size = len(payload)
                dst.addfile(m, io.BytesIO(payload))
            else:
                dst.addfile(m, data)

    rewrite_bundle(assets, "0.3.0", change)
    assert world.spi_update("install") == 1
    untouched(world)


def test_rejects_a_file_the_manifest_does_not_list(world):
    assets = world.release("0.3.0")

    def change(src, dst):
        import io

        for m in src:
            dst.addfile(m, src.extractfile(m))
        extra = tarfile.TarInfo("evil.sh")
        extra.size = 3
        dst.addfile(extra, io.BytesIO(b"hax"))

    rewrite_bundle(assets, "0.3.0", change)
    assert world.spi_update("install") == 1
    untouched(world)


def test_rejects_a_file_that_escapes_the_slot(world):
    assets = world.release("0.3.0")

    def change(src, dst):
        import io

        for m in src:
            dst.addfile(m, src.extractfile(m))
        extra = tarfile.TarInfo("../../escaped")
        extra.size = 3
        dst.addfile(extra, io.BytesIO(b"hax"))

    rewrite_bundle(assets, "0.3.0", change)
    assert world.spi_update("install") == 1
    untouched(world)
    assert not (world.boot / "escaped").exists() and not (world.tmp / "escaped").exists()


def test_rejects_a_missing_file(world):
    assets = world.release("0.3.0")

    def change(src, dst):
        for m in src:
            if m.name != "boot/vmlinuz-rpi":
                dst.addfile(m, src.extractfile(m))

    rewrite_bundle(assets, "0.3.0", change)
    assert world.spi_update("install") == 1
    untouched(world)


def test_needs_room_on_the_card(world, monkeypatch):
    world.release("0.3.0")
    monkeypatch.setattr(spi, "free_bytes", lambda boot: 1024)
    assert world.spi_update("install") == 1
    untouched(world)


def test_a_failed_download_leaves_nothing_behind(world):
    world.release("0.3.0")
    os.remove(world.github / "0.3.0-aarch64" / "spi-0.3.0-aarch64-update.tar")
    assert world.spi_update("install") == 1
    untouched(world)


def test_old_leftovers_are_cleaned_up(world):
    (world.boot / "slots" / ".tmp-0.2.9").mkdir()
    (world.boot / "slots" / ".tmp-0.2.9" / "junk").write_text("x" * 100)
    world.release("0.3.0")
    assert world.spi_update("install") == 0
    assert world.slots() == ["0.2.0", "0.3.0"]


def test_skips_versions_that_failed_before(world):
    world.release("0.3.0")
    (world.boot / "bad-versions.txt").write_text("0.3.0\n")
    assert world.spi_update("install") == 0
    untouched(world)


def test_does_not_install_while_the_current_version_is_on_trial(world):
    (world.boot / "slots" / "0.2.0" / ".trial").write_text("0.1.0\n")
    world.release("0.3.0")
    assert world.spi_update("install") == 1
    assert world.slots() == ["0.2.0"]


# --- the automatic part -------------------------------------------------------------


def test_off_does_nothing(world):
    world.release("0.3.0")
    world.settings("off")
    spi.check_and_update()
    untouched(world)


def test_notify_only_says_so(world):
    world.release("0.3.0")
    world.settings("notify")
    spi.check_and_update()
    untouched(world)
    assert (world.run / "update-available").read_text().strip() == "0.3.0"


def test_on_waits_for_the_music_to_stop(world):
    world.release("0.3.0")
    world.settings("on")
    world.set_audio(True)
    spi.check_and_update()
    untouched(world)
    world.set_audio(False)
    spi.check_and_update()
    assert world.active == "os_prefix=slots/0.3.0/" and world.rebooted


def test_level_is_followed(world):
    world.release("1.0.0")
    world.settings("on", "minor")
    spi.check_and_update()
    untouched(world)


def test_settings_default_to_on_and_major(world):
    assert spi.settings() == ("on", "major")
    world.settings("sometimes", "huge")
    assert spi.settings() == ("on", "major")


# --- trial, commit and rollback -----------------------------------------------------


def start_trial(world, version="0.3.0", previous="0.2.0"):
    world.make_slot_on_card(version)
    (world.boot / "slots" / version / ".trial").write_text(previous + "\n")
    (world.boot / "slot.txt").write_text(f"os_prefix=slots/{version}/\n")
    (world.tmp / "cmdline").write_text(f"quiet spi_slot={version}\n")
    (world.tmp / "spi-release").write_text(f"spi={version}\narch=aarch64\n")


@pytest.fixture
def healthy(monkeypatch):
    state = {"value": True}
    monkeypatch.setattr(spi, "is_healthy", lambda: state["value"])
    monkeypatch.setenv("SPI_HEALTHY_FOR", "2")
    monkeypatch.setenv("SPI_HEALTH_TIMEOUT", "5")
    return state


def test_a_working_new_version_is_kept_and_the_old_one_removed(world, healthy):
    start_trial(world)
    assert world.spi_update("health") == 0
    assert world.slots() == ["0.3.0"]
    assert world.active == "os_prefix=slots/0.3.0/"
    assert not (world.boot / "slots" / "0.3.0" / ".trial").exists()
    assert not world.rebooted


def test_a_broken_new_version_is_rolled_back(world, healthy, monkeypatch):
    start_trial(world)
    healthy["value"] = False
    monkeypatch.setenv("SPI_HEALTH_TIMEOUT", "1")
    assert world.spi_update("health") == 1
    assert world.active == "os_prefix=slots/0.2.0/"
    assert world.slots() == ["0.2.0"]
    assert (world.boot / "bad-versions.txt").read_text().split() == ["0.3.0"]
    assert world.rebooted


def test_health_does_nothing_when_not_on_trial(world, healthy):
    healthy["value"] = False
    assert world.spi_update("health") == 0
    untouched(world)


def test_a_version_that_keeps_failing_to_start_is_rolled_back(world):
    start_trial(world)
    for boot in (1, 2, 3):
        assert world.spi_update("boot-check") == 0
        assert (world.boot / "slots" / "0.3.0" / ".attempts").read_text().strip() == str(boot)
        assert world.active == "os_prefix=slots/0.3.0/" and not world.rebooted
    assert world.spi_update("boot-check") == 0
    assert world.active == "os_prefix=slots/0.2.0/"
    assert world.slots() == ["0.2.0"]
    assert world.rebooted


def test_rollback_needs_the_old_version_to_still_be_there(world, healthy, monkeypatch):
    start_trial(world, previous="0.1.0")
    healthy["value"] = False
    monkeypatch.setenv("SPI_HEALTH_TIMEOUT", "1")
    world.spi_update("health")
    assert world.active == "os_prefix=slots/0.3.0/" and not world.rebooted


def test_slot_txt_is_never_left_half_written(world):
    world.release("0.3.0")
    world.spi_update("install")
    assert sorted(p.name for p in world.boot.iterdir()) == ["slot.txt", "slots"]


# --- the rest -----------------------------------------------------------------------


def test_status(world, capsys):
    assert world.spi_update("status") == 0
    out = capsys.readouterr().out
    assert "0.2.0" in out and "auto_update=on" in out


def test_make_manifest_lists_every_file_with_its_checksum(tmp_path, capsys):
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "a" / "b" / "c").write_text("hello")
    (tmp_path / "a" / ".hidden").write_text("x")
    assert spi.main(["spi-update", "make-manifest", str(tmp_path / "a"), "1.2.3", "armv7", "x/bundle.tar"]) == 0
    manifest = json.loads(capsys.readouterr().out)
    assert manifest["version"] == "1.2.3" and manifest["arch"] == "armv7" and manifest["bundle"] == "bundle.tar"
    assert set(manifest["files"]) == {"b/c", ".hidden"}
    assert manifest["files"]["b/c"] == {
        "sha256": "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824",
        "size": 5,
    }

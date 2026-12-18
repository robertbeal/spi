"""Moving a player from the Python client (SPi 0.3.x) to sendspin-cli keeps its identity. No emulation needed."""

import base64
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import stat

import pytest

from conftest import ROOT

SCRIPT = os.path.join(ROOT, "overlay/usr/local/bin/spi-migrate")


def load():
    loader = importlib.machinery.SourceFileLoader("spi_migrate", SCRIPT)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("spi_migrate", loader))
    loader.exec_module(module)
    return module


spi = load()


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def key(n):
    return bytes([n]) * 32


def read_state(path):
    state = {}
    for line in open(path).read().splitlines():
        if line and not line.startswith("#"):
            name, _, value = line.partition(" = ")
            state[name] = value
    return state


def record(psk, server, last_used):
    return {
        "psk_id": b64(hashlib.sha256(psk).digest()),
        "psk": b64(psk),
        "server_id": b64(server),
        "used": True,
        "created_at": "2026-01-01T00:00:00+00:00",
        "last_used_at": last_used,
    }


@pytest.fixture
def dirs(tmp_path):
    old, new = tmp_path / "sendspin", tmp_path / "sendspin-cli"
    old.mkdir()
    return old, new


def write_old_player(old, **extra):
    (old / "identity-daemon.json").write_text(json.dumps({"private_key": b64(key(1))}))
    store = {
        "records": {
            "a": record(key(10), key(20), "2026-03-01T00:00:00+00:00"),
            "b": record(key(11), key(21), "2026-05-01T00:00:00+00:00"),
        },
        "pairing_config": {},
        "pairing_psk": {"psk_id": "x", "psk": b64(key(30))},
        "static_pin": None,
        "pin_failures": 0,
        "last_playback_server_id": b64(key(21)),
    }
    store.update(extra.pop("store", {}))
    (old / "pairing-store-daemon.json").write_text(json.dumps(store))
    settings = {"name": "Lounge", "player_volume": 42, "player_muted": True, "output_delay_ms": 40.0}
    settings.update(extra.pop("settings", {}))
    (old / "settings-daemon.json").write_text(json.dumps(settings))


def test_the_key_pair_is_carried_over_so_the_client_id_stays_the_same(dirs):
    old, new = dirs
    write_old_player(old)
    assert spi.migrate(str(old), str(new)) is True
    assert read_state(new / "state")["blob-keypair"] == key(1).hex()


def test_pairings_are_carried_over_most_recently_used_first(dirs):
    old, new = dirs
    write_old_player(old)
    spi.migrate(str(old), str(new))
    state = read_state(new / "state")
    assert state["blob-rec_0"] == (key(11) + key(21)).hex()
    assert state["blob-rec_1"] == (key(10) + key(20)).hex()
    assert "blob-rec_2" not in state
    assert state["blob-pairing_psk"] == key(30).hex()
    assert state["blob-last_played"] == key(21).hex()


def test_volume_mute_and_output_delay_are_carried_over(dirs):
    old, new = dirs
    write_old_player(old)
    spi.migrate(str(old), str(new))
    state = read_state(new / "state")
    assert (state["volume"], state["muted"], state["static-delay-ms"]) == ("42", "true", "40")


def test_old_settings_names_and_out_of_range_values_are_tolerated(dirs):
    old, new = dirs
    write_old_player(old)
    (old / "settings-daemon.json").write_text(
        json.dumps({"player_volume": 250, "player_muted": "maybe", "static_delay_ms": -9000})
    )
    spi.migrate(str(old), str(new))
    state = read_state(new / "state")
    assert state["volume"] == "100" and "muted" not in state and state["static-delay-ms"] == "5000"


def test_at_most_twelve_pairings_are_kept(dirs):
    old, new = dirs
    write_old_player(old)
    records = {str(i): record(key(i), key(100 + i), f"2026-01-{i + 1:02d}T00:00:00+00:00") for i in range(15)}
    store = json.loads((old / "pairing-store-daemon.json").read_text())
    store["records"] = records
    (old / "pairing-store-daemon.json").write_text(json.dumps(store))
    spi.migrate(str(old), str(new))
    state = read_state(new / "state")
    slots = [k for k in state if k.startswith("blob-rec_")]
    assert len(slots) == 12
    assert state["blob-rec_0"] == (key(14) + key(114)).hex(), "the newest comes first"
    assert (key(0) + key(100)).hex() not in state.values(), "the oldest are the ones dropped"


def test_a_damaged_record_is_skipped_and_the_rest_still_move(dirs):
    old, new = dirs
    write_old_player(old, store={"records": {"bad": {"psk": "short", "server_id": "x"}, "n": "not a record",
                                              "ok": record(key(12), key(22), "2026-04-01T00:00:00+00:00")}})
    spi.migrate(str(old), str(new))
    state = read_state(new / "state")
    assert state["blob-rec_0"] == (key(12) + key(22)).hex() and "blob-rec_1" not in state


def test_nothing_to_do_without_an_old_identity(dirs):
    old, new = dirs
    assert spi.migrate(str(old), str(new)) is False
    assert not new.exists()
    (old / "identity-daemon.json").write_text("{not json")
    assert spi.migrate(str(old), str(new)) is False
    (old / "identity-daemon.json").write_text(json.dumps({"private_key": b64(b"too short")}))
    assert spi.migrate(str(old), str(new)) is False
    assert not new.exists()


def test_an_existing_state_file_is_never_touched(dirs):
    old, new = dirs
    write_old_player(old)
    new.mkdir()
    (new / "state").write_text("blob-keypair = 00\n")
    assert spi.migrate(str(old), str(new)) is False
    assert (new / "state").read_text() == "blob-keypair = 00\n"


def test_running_twice_changes_nothing(dirs):
    old, new = dirs
    write_old_player(old)
    assert spi.migrate(str(old), str(new)) is True
    first = (new / "state").read_bytes()
    assert spi.migrate(str(old), str(new)) is False
    assert (new / "state").read_bytes() == first


def test_the_old_files_are_left_alone_so_a_rollback_still_finds_them(dirs):
    old, new = dirs
    write_old_player(old)
    before = {p.name: p.read_bytes() for p in old.iterdir()}
    spi.migrate(str(old), str(new))
    assert {p.name: p.read_bytes() for p in old.iterdir()} == before


def test_the_state_is_private_and_in_the_format_sendspin_cli_reads(dirs):
    old, new = dirs
    write_old_player(old)
    spi.migrate(str(old), str(new))
    assert stat.S_IMODE((new / "state").stat().st_mode) == 0o600
    assert stat.S_IMODE(new.stat().st_mode) == 0o700
    lines = (new / "state").read_text().splitlines()
    assert lines[0].startswith("#")
    assert all(" = " in line for line in lines[1:])
    assert lines[1:] == sorted(lines[1:])
    assert not [p for p in new.iterdir() if p.name != "state"], "no temporary file is left behind"

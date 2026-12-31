"""Encrypted store round-trip, tamper/wrong-key refusal, versions, and encrypted backups."""

from __future__ import annotations

import argparse
import stat
from pathlib import Path

import pytest

from conftest import Terminal

PASS = "correct horse battery"


def set_value(vault, key, value):
    with vault.write() as connection:
        connection.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


def get_value(vault, key):
    with vault.read() as connection:
        row = connection.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row[0] if row else None


def fresh(tmp_path, mod, name):
    return mod("vault").Vault(
        tmp_path / name, keys=mod("device_key").DeviceKeys(tmp_path / name, use_keychain=False)
    )


def test_round_trip_and_plaintext_never_on_disk(vault):
    set_value(vault, "k", "SECRET-PEANUT-WORDS")
    assert get_value(vault, "k") == "SECRET-PEANUT-WORDS"
    for path in [vault.store_path, *vault.version_files()]:
        blob = path.read_bytes()
        assert b"SECRET-PEANUT-WORDS" not in blob
        assert b"SQLite format" not in blob
    assert stat.S_IMODE(vault.store_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(vault.keys.file_path.stat().st_mode) == 0o600


def test_read_does_not_save_and_failed_write_saves_nothing(vault):
    before = vault.store_path.read_bytes()
    assert get_value(vault, "missing") is None
    assert vault.store_path.read_bytes() == before
    with pytest.raises(RuntimeError):
        with vault.write() as connection:
            connection.execute("INSERT INTO settings(key,value) VALUES('a','b')")
            raise RuntimeError("boom")
    assert vault.store_path.read_bytes() == before


def test_fresh_nonce_each_save(vault):
    seen = set()
    for number in range(5):
        set_value(vault, "k", "same")
        seen.add(vault.store_path.read_bytes())
    assert len(seen) == 5


def test_wrong_device_key_or_missing_key_refused_and_file_untouched(vault, mod):
    set_value(vault, "k", "v")
    before = vault.store_path.read_bytes()
    vault.keys.create()
    with pytest.raises(mod("vault").Refused):
        get_value(vault, "k")
    assert vault.store_path.read_bytes() == before
    vault.keys.file_path.unlink()
    with pytest.raises(mod("vault").Refused):
        get_value(vault, "k")
    assert vault.store_path.read_bytes() == before


@pytest.mark.parametrize("where", ["magic", "version", "header", "nonce", "body", "tag"])
def test_tamper_refused_and_untouched(vault, mod, where):
    set_value(vault, "k", "v")
    blob = bytearray(vault.store_path.read_bytes())
    header_length = int.from_bytes(blob[5:9], "big")
    body = 9 + header_length
    position = {
        "magic": 0,
        "version": 4,
        "header": 20,
        "nonce": body + 1,
        "body": body + 40,
        "tag": len(blob) - 1,
    }[where]
    blob[position] ^= 0x01
    vault.store_path.write_bytes(bytes(blob))
    with pytest.raises(mod("vault").Refused):
        get_value(vault, "k")
    assert vault.store_path.read_bytes() == bytes(blob)


def test_recovery_on_new_device_and_wrong_code(vault, mod):
    set_value(vault, "k", "kept")
    vault.keys.file_path.unlink()
    before = vault.store_path.read_bytes()
    with pytest.raises(mod("vault").Refused):
        vault.recover("AAAA-" * 7 + "AAAA")
    assert vault.store_path.read_bytes() == before
    vault.recover(vault.recovery_code.lower().replace("-", " "))
    assert get_value(vault, "k") == "kept"


def test_keeps_last_seven_versions_in_order(vault):
    for number in range(12):
        set_value(vault, "counter", str(number))
    files = vault.version_files()
    assert len(files) == 7
    current = vault.store_path.read_bytes()
    seen = []
    for path in files:
        vault.store_path.write_bytes(path.read_bytes())
        seen.append(get_value(vault, "counter"))
    vault.store_path.write_bytes(current)
    assert seen == ["4", "5", "6", "7", "8", "9", "10"]


def _with_code(vault, then):
    return lambda prompt: getattr(vault, "recovery_code", "") if prompt == "Recovery code: " else then(prompt)


def run_backup(cli, vault, path, secret=PASS):
    out = Terminal()
    code = cli.cmd_backup(
        argparse.Namespace(path=str(path), output=str(path)),
        vault=vault,
        read_secret=_with_code(vault, lambda _p: secret),
        stdin=Terminal(),
        stdout=out,
    )
    return code, out.getvalue()


def run_restore(cli, vault, path, secret=PASS, typed=None):
    out = Terminal()
    code = cli.cmd_restore(
        argparse.Namespace(path=str(path)),
        vault=vault,
        read_secret=_with_code(vault, lambda _p: secret),
        read_line=(lambda _p: typed) if typed is not None else (lambda _p: pytest.fail("should not ask")),
        stdin=Terminal(),
        stdout=out,
    )
    return code, out.getvalue()


def filled(vault, mod):
    handle = mod("commands").handle
    handle("save Priya is allergic to peanuts", platform="cli", vault=vault)
    handle("save Priya sees a therapist", platform="desktop", vault=vault)
    return vault


def test_backup_round_trip_into_new_store(vault, mod, tmp_path):
    filled(vault, mod)
    cli = mod("cli")
    path = tmp_path / "b.mfbk"
    assert run_backup(cli, vault, path)[0] == 0
    blob = path.read_bytes()
    assert b"peanuts" not in blob and b"SQLite format" not in blob
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

    target = fresh(tmp_path, mod, "new")
    code, output = run_restore(cli, target, path)
    assert code == 0 and "Restored." in output and "recovery code" in output
    assert "allergic to peanuts" in mod("commands").handle("priya allergic", platform="cli", vault=target)
    # the new recovery code shown once works on a later device
    code_line = [line for line in output.splitlines() if line.count("-") == 7][0]
    target.keys.file_path.unlink()
    target.recover(code_line)
    assert "allergic" in mod("commands").handle("priya allergic", platform="cli", vault=target)


def test_backup_wrong_passphrase_refused(vault, mod, tmp_path):
    filled(vault, mod)
    cli = mod("cli")
    path = tmp_path / "b.mfbk"
    run_backup(cli, vault, path)
    target = fresh(tmp_path, mod, "new")
    code, output = run_restore(cli, target, path, secret="not the passphrase")
    assert code == 1 and "doesn't open" in output and not target.exists()


def test_export_is_plaintext_after_typed_confirmation(vault, mod, tmp_path):
    filled(vault, mod)
    cli = mod("cli")
    path = tmp_path / "out.json"
    out = Terminal()
    assert cli.cmd_export(
        argparse.Namespace(path=str(path)),
        vault=vault,
        read_secret=lambda prompt: vault.recovery_code if prompt == "Recovery code: " else "",
        read_line=lambda _p: "no",
        stdin=Terminal(),
        stdout=out,
    ) == 1
    assert not path.exists()
    out = Terminal()
    assert cli.cmd_export(
        argparse.Namespace(path=str(path)),
        vault=vault,
        read_secret=lambda prompt: vault.recovery_code if prompt == "Recovery code: " else "",
        read_line=lambda _p: "EXPORT",
        stdin=Terminal(),
        stdout=out,
    ) == 0
    assert "allergic to peanuts" in path.read_text()

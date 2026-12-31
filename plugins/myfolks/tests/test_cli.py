"""CLI flows: setup/recover/pair/import through the SDK CLI commands and injected terminals."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from hermes_sdk import OAuthError, OAuthStatus
from hermes_sdk.testing import FakeOAuth
from conftest import Terminal, cli_ui, make_services, messaging_session, run_slash

CODE = re.compile(r"[A-Z2-7]{4}(?:-[A-Z2-7]{4}){7}")
FIXTURES = Path(__file__).parent / "fixtures"
PASS = "correct horse battery"


def fresh(tmp_path, mod, name="data"):
    return mod("vault").Vault(
        tmp_path / name, keys=mod("device_key").DeviceKeys(tmp_path / name, use_keychain=False)
    )


def test_lowlevel_setup_shows_code_once_and_needs_terminal(tmp_path, mod):
    vault = fresh(tmp_path, mod)
    out = Terminal()
    assert mod("cli").cmd_setup(None, vault=vault, stdout=out) == 0
    code = CODE.search(out.getvalue()).group(0)
    assert vault.check_recovery_code(code)
    # second setup refuses and prints the already message
    out2 = Terminal()
    assert mod("cli").cmd_setup(None, vault=vault, stdout=out2) == 1
    assert "already set up" in out2.getvalue()
    # a non-terminal stream is refused without creating a store
    other = fresh(tmp_path, mod, "other")
    import io

    assert mod("cli").cmd_setup(None, vault=other, stdout=io.StringIO()) == 1
    assert not other.exists()


def test_lowlevel_recover_and_pair_requires_recovery_code(tmp_path, mod):
    vault = fresh(tmp_path, mod)
    code = mod("cli").create_store(vault, surface="test")
    rec_out = Terminal()
    assert mod("cli").cmd_recover(None, vault=vault, read_code=lambda _p: "wrong", stdout=rec_out) == 1
    assert "doesn't open" in rec_out.getvalue()
    assert mod("cli").cmd_pair(
        None,
        vault=vault,
        read_secret=lambda _p: "wrong-code",
        stdin=Terminal(),
        stdout=Terminal(),
    ) == 1
    out = Terminal()
    assert mod("cli").cmd_pair(
        None,
        vault=vault,
        read_secret=lambda _p: code,
        stdin=Terminal(),
        stdout=out,
    ) == 0
    pairing = out.getvalue().strip().splitlines()[-1].split()[-1]
    assert len(pairing) == 8
    with vault.write() as connection:
        assert mod("owner").try_pair(connection, "telegram", "222", pairing) is True
    # recover with the right code after losing the device key
    vault.keys.file_path.unlink()
    out = Terminal()
    assert mod("cli").cmd_recover(None, vault=vault, read_code=lambda _p: code, stdout=out) == 0
    assert "Recovered" in out.getvalue()


def test_sdk_cli_setup_and_recover(make_host, mod):
    host = make_host(ui=cli_ui())
    with host:
        result = host.run_command("myfolks setup", [])
        assert result.status == 0
        code = CODE.search(result.text).group(0)
        assert "recovery code" in result.text
        assert "eva myfolks backup" in result.text
        assert "Eva" in result.text and "Hermes" not in result.text
        after = host.run_command("myfolks", [])
        assert after.status == 0 and "Usage: eva myfolks" in after.text


def test_sdk_cli_import_and_query(make_host):
    from conftest import load_plugin

    host = make_host(ui=cli_ui())
    with host:
        assert host.run_command("myfolks setup", []).status == 0
        imported = host.run_command("myfolks import", [str(FIXTURES / "contacts_21.vcf")])
        assert imported.status == 0
        assert imported.text.startswith("Imported. New: 2. Merged: 0. To review: 0.")
        services = host.services.to_services()
        answer = load_plugin().run_slash_command(services, "jürgen")
        assert answer.startswith("Jürgen Müller")


def test_sdk_cli_noninteractive_refuses_setup(make_host):
    host = make_host()  # no CliUI -> not interactive
    with host:
        result = host.run_command("myfolks setup", [])
        assert result.status == 1
        assert "terminal" in result.text.lower()


def test_sdk_cli_login_status_logout(make_host):
    oauth = FakeOAuth()
    host = make_host(
        oauth=oauth,
        secrets={"MYFOLKS_GOOGLE_CLIENT_ID": "client-id", "MYFOLKS_GOOGLE_CLIENT_SECRET": "client-secret"},
    )
    with host:
        login = host.run_command("myfolks login", ["--no-browser"])
        assert login.status == 0 and "signed in" in login.text
        assert oauth.status("google").signed_in is True
        status = host.run_command("myfolks status", [])
        assert status.status == 0 and "google: signed_in (signed in)" in status.text
        logout = host.run_command("myfolks logout", [])
        assert logout.status == 0 and "Logged out" in logout.text
        assert oauth.status("google").signed_in is False


def test_sdk_cli_login_saves_client_values_and_handles_missing(make_host):
    oauth = FakeOAuth()
    host = make_host(oauth=oauth)
    with host:
        missing = host.run_command("myfolks login", [])
        assert missing.status == 1
        assert "MYFOLKS_GOOGLE_CLIENT_ID" in missing.text
        saved = host.run_command(
            "myfolks login", ["--client-id", "my-id", "--client-secret", "my-secret", "--no-browser"]
        )
        assert saved.status == 0
        assert host.services.secrets.get("MYFOLKS_GOOGLE_CLIENT_ID") == "my-id"
        assert host.services.secrets.get("MYFOLKS_GOOGLE_CLIENT_SECRET") == "my-secret"
        assert oauth.status("google").signed_in is True


def test_sdk_cli_login_reports_oauth_error(make_host, monkeypatch):
    class Backend(FakeOAuth):
        def sign_in(self, client, **kwargs):
            raise OAuthError("refused by sign-in", "refused")

    host = make_host(
        oauth=Backend(),
        secrets={"MYFOLKS_GOOGLE_CLIENT_ID": "id", "MYFOLKS_GOOGLE_CLIENT_SECRET": "secret"},
    )
    with host:
        result = host.run_command("myfolks login", ["--no-browser"])
        assert result.status == 1 and "sign-in failed" in result.text

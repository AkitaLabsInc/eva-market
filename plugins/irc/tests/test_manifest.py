"""The manifest keeps its Eva identity, licence, tool list, disclosure and a floor-only gate."""

from __future__ import annotations

import re
from pathlib import Path

PLUGIN_YAML = Path(__file__).resolve().parents[1] / "plugin.yaml"
ROOT = PLUGIN_YAML.parent

TOOLS = (
    "irc_channels",
    "irc_history",
    "irc_join",
    "irc_part",
    "irc_send",
    "irc_status",
)

SCHEMA_KEYS = {
    "server",
    "port",
    "tls",
    "use_tls_verify",
    "tls_ca_file",
    "nick",
    "username",
    "realname",
    "channels",
    "default_channel",
    "sasl_username",
    "mention_required",
    "reconnect_seconds",
    "reconnect_max_seconds",
    "message_limit",
    "history_limit",
    "ping_interval",
    "connect_timeout",
    "dedupe_seconds",
}

OPTIONAL_ENV = {
    "EVA_IRC_SERVER",
    "EVA_IRC_PORT",
    "EVA_IRC_TLS",
    "EVA_IRC_NICK",
    "EVA_IRC_CHANNELS",
    "EVA_IRC_DEFAULT_CHANNEL",
    "EVA_IRC_SASL_USERNAME",
    "EVA_IRC_SASL_PASSWORD",
    "EVA_IRC_SERVER_PASSWORD",
    "EVA_IRC_ALLOWED_USERS",
    "EVA_IRC_HOME_CHANNEL",
}


def _manifest_text() -> str:
    return PLUGIN_YAML.read_text(encoding="utf-8")


def test_requires_hermes_is_a_floor_not_a_ceiling():
    match = re.search(r'^requires_hermes:\s*["\']?([^"\'\s#]+)', _manifest_text(), re.MULTILINE)
    assert match is not None, "plugin.yaml must declare requires_hermes"
    spec = match.group(1)
    assert "<" not in spec, "requires_hermes must stay a floor, never a ceiling"
    assert re.match(r"^>=\d+(?:\.\d+){0,2}$", spec)
    assert spec == ">=1.1.0"


def test_identity_version_and_credit():
    text = _manifest_text()
    assert re.search(r"^name:\s*irc\s*$", text, re.MULTILINE)
    assert re.search(r"^label:\s*IRC\s*$", text, re.MULTILINE)
    assert re.search(r"^kind:\s*platform\s*$", text, re.MULTILINE)
    assert re.search(r"^version:\s*[\"']?0\.1\.0[\"']?\s*$", text, re.MULTILINE)
    assert re.search(r"^author:\s*Akita Labs\s*$", text, re.MULTILINE)
    assert re.search(r"^license:\s*MIT\s*$", text, re.MULTILINE)
    assert re.search(
        r"^homepage:\s*https://github\.com/AkitaLabsInc/eva-market/tree/main/plugins/irc\s*$",
        text,
        re.MULTILINE,
    )


def test_description_discloses_hosts_ports_files_and_allowlist():
    text = _manifest_text()
    description = text.split("description:", 1)[1].split("requires_hermes:", 1)[0]
    flat = " ".join(description.split())
    for needle in (
        "one outbound IRC connection",
        "server:port",
        "TCP or TLS",
        "EVA_IRC_SERVER_PASSWORD",
        "EVA_IRC_SASL_PASSWORD",
        "EVA_IRC_ALLOWED_USERS",
        "empty refuses every sender",
        "services.data_dir/irc_state.sqlite3",
        "SQLite ring buffer",
        "no subprocesses",
        "no telemetry",
    ):
        assert needle in flat, f"disclosure missing {needle!r}"


def test_tools_listed():
    text = _manifest_text()
    provides = text.split("provides_tools:", 1)[1].split("provides_hooks:", 1)[0]
    listed = set(re.findall(r"^\s*-\s*(\S+)\s*$", provides, re.MULTILINE))
    assert listed == set(TOOLS)


def test_optional_env_declares_every_environment_name_and_marks_secrets():
    text = _manifest_text()
    section = text.split("optional_env:", 1)[1].split("config_schema:", 1)[0]
    items = re.findall(r"^  - name:\s*(\S+)\n((?:    .*\n?)+)", section, re.MULTILINE)
    declared = dict(items)
    assert set(declared) == OPTIONAL_ENV
    for name in ("EVA_IRC_SERVER_PASSWORD", "EVA_IRC_SASL_PASSWORD"):
        assert "password: true" in declared[name], f"{name} must be marked password: true"
    for name in ("EVA_IRC_ALLOWED_USERS", "EVA_IRC_HOME_CHANNEL", "EVA_IRC_SERVER"):
        assert "password: false" in declared[name]


def test_config_schema_covers_the_documented_settings():
    text = _manifest_text()
    section = text.split("config_schema:", 1)[1]
    keys = set(re.findall(r"^  ([a-z_][a-z0-9_]*):\s*$", section, re.MULTILINE))
    assert SCHEMA_KEYS <= keys, f"missing schema keys: {sorted(SCHEMA_KEYS - keys)}"
    # every schema entry has a type, default and description
    for key in SCHEMA_KEYS:
        rest = section.split(f"  {key}:", 1)[1]
        block = re.split(r"\n  (?=[a-z_])", rest, maxsplit=1)[0]
        assert "type:" in block and "default:" in block and "description:" in block, key


def test_no_platform_gates_and_mit_license_file():
    root = ROOT
    license_text = (root / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in license_text
    assert "Akita Labs" in license_text
    assert not re.search(r"^platforms:", _manifest_text(), re.MULTILINE)


def test_readme_covers_ircd_setup_on_every_target_os():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for needle in (
        "pkgin install ngircd",
        "pkg install ngircd",
        "apt install ngircd",
        "ngircd",
        "Adamantium",
        "EVA_IRC_ALLOWED_USERS",
        "EVA_IRC_HOME_CHANNEL",
        "EVA_IRC_SERVER_PASSWORD",
        "EVA_IRC_SASL_PASSWORD",
        "standalone_send",
        "eva irc status",
        "eva irc channels",
        "eva irc send",
        "eva irc history",
    ):
        assert needle in readme, f"README missing {needle!r}"

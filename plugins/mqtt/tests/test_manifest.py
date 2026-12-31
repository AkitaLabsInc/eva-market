"""The manifest keeps its Eva identity, licence, disclosure and a floor-only version gate.

Eva checks ``requires_hermes`` before importing a plugin and skips it when the spec
rejects the running version. An upper bound therefore turns every newer Eva minor into a
silent outage, so the declared range must stay a floor.
"""

from __future__ import annotations

import re
from pathlib import Path

PLUGIN_YAML = Path(__file__).resolve().parents[1] / "plugin.yaml"


def _manifest_text() -> str:
    return PLUGIN_YAML.read_text(encoding="utf-8")


def test_requires_hermes_is_a_floor_not_a_ceiling():
    match = re.search(r'^requires_hermes:\s*["\']?([^"\'\s#]+)', _manifest_text(), re.MULTILINE)
    assert match is not None, "plugin.yaml must declare requires_hermes"
    spec = match.group(1)
    assert "<" not in spec, (
        "requires_hermes must stay a floor: Eva skips the plugin before import when the "
        "range rejects the running version, so a ceiling breaks every future minor release"
    )
    assert re.match(r"^>=\d+(?:\.\d+){0,2}$", spec), "requires_hermes must be a >= floor"
    assert spec == ">=1.1.0"


def test_identity_version_and_credit():
    text = _manifest_text()
    assert re.search(r"^name:\s*mqtt\s*$", text, re.MULTILINE)
    assert re.search(r"^version:\s*[\"']?0\.8\.0[\"']?\s*$", text, re.MULTILINE)
    assert re.search(r"^author:\s*Akita Labs\s*$", text, re.MULTILINE)
    assert re.search(r"^license:\s*MIT\s*$", text, re.MULTILINE)
    assert re.search(
        r"^homepage:\s*https://github\.com/AkitaLabsInc/eva-market/tree/main/plugins/mqtt\s*$",
        text, re.MULTILINE,
    )
    assert "Jason Swindle" in text
    assert "hermes-mqtt" in text


def test_description_discloses_the_platform_and_sdk_limits():
    text = _manifest_text()
    description = text.split("description:", 1)[1].split("requires_hermes:", 1)[0]
    flat = " ".join(description.split())
    for needle in (
        "one outbound broker connection",
        "publisher the broker ACL admits",
        "EVA_MQTT_ALLOWED_USERS",
        "eva cron run",
        "cross-platform deliver",
    ):
        assert needle in flat, f"disclosure missing {needle!r}"


def test_no_platform_gates_and_mit_license_file():
    root = PLUGIN_YAML.parent
    license_text = (root / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in license_text
    assert "Jason Swindle" in license_text
    assert not re.search(r"^platforms:", _manifest_text(), re.MULTILINE)

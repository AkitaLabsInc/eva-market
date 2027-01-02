"""Face Recognizer: consent gating, matching threshold, anonymous unknowns and forget (offline)."""
from __future__ import annotations

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices

from face_recognizer_test_support import ROOT, load_package, submodule


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(["face_enroll", "face_match", "face_people", "face_sightings", "face_status"])
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: face-recognizer" in text and "manifest_version: 2" in text


def test_consent_required_and_enrollment(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    assert isinstance(tools.enroll(services, tools.EnrollParams(name="Alice", embeddings=[[1.0, 0.0, 0.0]], consent=False)), ToolError)
    enrolled = tools.enroll(services, tools.EnrollParams(
        name="Alice", embeddings=[[1.0, 0.0, 0.0], [0.9, 0.1, 0.0]], consent=True,
        consent_ref="signed 2027-01-01"))
    assert enrolled["person"]["name"] == "Alice" and enrolled["samples"] == 2
    assert enrolled["person"]["consent"] is True
    people = tools.people(services, tools.PeopleParams())
    assert people["count"] == 1
    assert isinstance(tools.enroll(services, tools.EnrollParams(name="Bad", embeddings=[[1, 2], [1, 2, 3]], consent=True)), ToolError)


def test_match_known_unknown_threshold_and_sightings(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    tools.enroll(services, tools.EnrollParams(name="Alice", embeddings=[[1.0, 0.0, 0.0]], consent=True))
    known = tools.match(services, tools.MatchParams(embedding=[0.99, 0.01, 0.0], camera="north-gate"))
    assert known["matched"] is True and known["person"]["name"] == "Alice"
    assert known["similarity"] > 0.99
    assert known["sighting"]["redacted"] is False
    weak = tools.match(services, tools.MatchParams(embedding=[0.8, 0.6, 0.0], camera="north-gate"))
    assert weak["matched"] is True  # 0.8 >= default 0.78
    unknown = tools.match(services, tools.MatchParams(embedding=[0.0, 0.0, 1.0], camera="yard"))
    assert unknown["matched"] is False and unknown.get("unknown") is True and unknown["person"] is None
    assert unknown["sighting"]["person_id"] is None and unknown["sighting"]["redacted"] is True
    assert "person_name" not in unknown["sighting"] or not unknown["sighting"].get("person_name")
    strict = tools.match(services, tools.MatchParams(embedding=[0.8, 0.6, 0.0], threshold=0.9,
                                                     camera="north-gate"))
    assert strict["matched"] is False
    sightings = tools.sightings(services, tools.SightingsParams(known=True))
    assert sightings["count"] == 2
    unknowns = tools.sightings(services, tools.SightingsParams(known=False))
    assert unknowns["count"] == 2
    summary = tools.status(services)
    assert summary["people"] == 1 and summary["sightings"] == 4 and summary["unknown_sightings"] == 2


def test_forget_removes_vectors_and_anonymises_sightings(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    person = tools.enroll(services, tools.EnrollParams(name="Bob", embeddings=[[0.0, 1.0, 0.0]],
                                                       consent=True))["person"]
    tools.match(services, tools.MatchParams(embedding=[0.0, 1.0, 0.0]))
    result = tools.people(services, tools.PeopleParams(action="forget", person_id=person["id"]))
    assert result["forgotten"] == person["id"] and result["samples_removed"] == 1
    assert result["sightings_anonymised"] == 1
    status = tools.status(services)
    assert status["people"] == 0 and status["samples"] == 0 and status["unknown_sightings"] == 1
    assert isinstance(tools.match(services, tools.MatchParams(embedding=[])), ToolError)

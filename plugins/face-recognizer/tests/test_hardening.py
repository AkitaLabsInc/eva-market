"""Face Recognizer hardening: consent gate, thresholds, anonymisation, forget (offline)."""
from __future__ import annotations

import math

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices

from face_recognizer_test_support import submodule


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _err(result, reason=None):
    assert isinstance(result, ToolError), result
    if reason is not None:
        assert result.details.get("reason") == reason, result
    return result


def _enroll(tools, services, name="Alice", embeddings=None, **kw):
    return tools.enroll(services, tools.EnrollParams(
        name=name, embeddings=embeddings or [[1.0, 0.0, 0.0]], consent=True, **kw))


def test_consent_gate_refuses_and_stores_nothing(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    # explicit False, and the omitted-default False, both refuse
    _err(tools.enroll(services, tools.EnrollParams(
        name="Alice", embeddings=[[1.0, 0.0]], consent=False)), "no_consent")
    _err(tools.enroll(services, tools.EnrollParams(
        name="Alice", embeddings=[[1.0, 0.0]])), "no_consent")
    assert tools.people(services, tools.PeopleParams())["count"] == 0
    status = tools.status(services)
    assert status["people"] == 0 and status["samples"] == 0
    # the store gate is identity-strict: truthy non-True values do not pass
    store = submodule("store")
    svc = store.FaceStore(services)
    for sneaky in (1, "true", "yes"):
        with pytest.raises(store.FaceError):
            svc.enroll(name="Mallory", embeddings=[[1.0, 0.0]], consent=sneaky)
    assert tools.people(services, tools.PeopleParams())["count"] == 0
    # consent_ref/notes are stored verbatim on the person
    ok = _enroll(tools, services, consent_ref="form 2027-01", notes="gate staff")
    person = ok["person"]
    assert person["consent_ref"] == "form 2027-01" and person["notes"] == "gate staff"
    assert person["consent"] is True and person["active"] is True and person["samples"] == 1


def test_enroll_validation(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)
    _err(tools.enroll(services, tools.EnrollParams(
        name="  ", embeddings=[[1.0, 0.0]], consent=True)), "bad_person")
    _err(tools.enroll(services, tools.EnrollParams(
        name="A", embeddings=[], consent=True)), "bad_embedding")
    _err(tools.enroll(services, tools.EnrollParams(
        name="A", embeddings=[[]], consent=True)), "bad_embedding")
    _err(tools.enroll(services, tools.EnrollParams(
        name="A", embeddings=[[1.0, 0.0], [1.0, 0.0, 0.0]], consent=True)), "bad_embedding")
    svc = store.FaceStore(services)
    for bad_vectors in ([[True, False]], [["1", "0"]], [[math.inf, 0.0]],
                        [[math.nan, 0.0]], [[0.0] * 1025], "not-a-list"):
        with pytest.raises(store.FaceError):
            svc.enroll(name="A", embeddings=bad_vectors, consent=True)
    assert tools.people(services, tools.PeopleParams())["count"] == 0
    # duplicate names are allowed as separate people (no uniqueness rule)
    one = _enroll(tools, services, name="Sam")
    two = _enroll(tools, services, name="Sam", embeddings=[[0.0, 1.0, 0.0]])
    assert one["person"]["id"] != two["person"]["id"]
    assert tools.people(services, tools.PeopleParams())["count"] == 2


def test_cosine_helper():
    store = submodule("store")
    assert store.cosine([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert store.cosine([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert store.cosine([1.0, 0.0], [-1.0, 0.0]) == pytest.approx(-1.0)
    assert store.cosine([1.0, 0.0], [1.0, 0.0, 0.0]) == 0.0   # dimension mismatch
    assert store.cosine([0.0, 0.0], [1.0, 0.0]) == 0.0        # zero vector
    assert store.cosine([], [1.0]) == 0.0


def test_threshold_boundary_is_inclusive(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    _enroll(tools, services, embeddings=[[1.0, 0.0, 0.0]])
    # [4,3,0] has cosine exactly 0.8 with [1,0,0]
    at = tools.match(services, tools.MatchParams(embedding=[4.0, 3.0, 0.0], threshold=0.8))
    assert at["matched"] is True and at["similarity"] == pytest.approx(0.8)
    assert at["threshold"] == 0.8
    above = tools.match(services, tools.MatchParams(embedding=[4.0, 3.0, 0.0], threshold=0.81))
    assert above["matched"] is False and above["unknown"] is True and above["person"] is None
    assert above["similarity"] == pytest.approx(0.8)
    # configured default threshold applies when no override is given
    strict_services = _services(tmp_path / "strict", match_threshold=0.9)
    _enroll(tools, strict_services)
    out = tools.match(strict_services, tools.MatchParams(embedding=[0.8, 0.6, 0.0]))
    assert out["matched"] is False and out["threshold"] == 0.9


def test_best_person_and_best_sample_win(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    _enroll(tools, services, name="Alice", embeddings=[[1.0, 0.0, 0.0], [0.0, 0.0, 1.0]])
    _enroll(tools, services, name="Bob", embeddings=[[0.0, 1.0, 0.0]])
    # closer to Alice's second sample than to anything else
    by_second = tools.match(services, tools.MatchParams(embedding=[0.0, 0.1, 0.99]))
    assert by_second["person"]["name"] == "Alice" and by_second["similarity"] > 0.99
    by_bob = tools.match(services, tools.MatchParams(embedding=[0.05, 0.99, 0.0]))
    assert by_bob["person"]["name"] == "Bob"
    identical = tools.match(services, tools.MatchParams(embedding=[1.0, 0.0, 0.0]))
    assert identical["similarity"] == pytest.approx(1.0)


def test_no_people_and_mismatched_dimensions_are_unknown(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    lonely = tools.match(services, tools.MatchParams(embedding=[1.0, 0.0], camera="gate"))
    assert lonely["matched"] is False and lonely["similarity"] is None
    assert lonely["sighting"]["person_id"] is None and lonely["sighting"]["redacted"] is True
    _enroll(tools, services, embeddings=[[1.0, 0.0, 0.0]])
    mismatched = tools.match(services, tools.MatchParams(embedding=[1.0, 0.0]))
    assert mismatched["matched"] is False and mismatched["similarity"] == pytest.approx(0.0)
    zero = tools.match(services, tools.MatchParams(embedding=[0.0, 0.0, 0.0]))
    assert zero["matched"] is False and zero["similarity"] == pytest.approx(0.0)


def test_record_unknown_false_skips_sighting(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    _enroll(tools, services)
    before = tools.status(services)["sightings"]
    out = tools.match(services, tools.MatchParams(
        embedding=[0.0, 0.0, 1.0], record_unknown=False))
    assert out["matched"] is False and out["sighting"] is None
    assert tools.status(services)["sightings"] == before
    # known matches are still recorded even with record_unknown=False
    known = tools.match(services, tools.MatchParams(
        embedding=[1.0, 0.0, 0.0], record_unknown=False))
    assert known["matched"] is True and known["sighting"] is not None
    assert tools.status(services)["sightings"] == before + 1


def test_unknown_redacted_setting_off(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, unknown_redacted=False)
    _enroll(tools, services)
    out = tools.match(services, tools.MatchParams(embedding=[0.0, 0.0, 1.0]))
    assert out["matched"] is False
    assert out["sighting"]["redacted"] is False and out["sighting"]["person_id"] is None
    assert out["sighting"]["person_name"] is None


def test_stranger_anonymization_and_known_sighting_shape(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    person = _enroll(tools, services)["person"]
    known = tools.match(services, tools.MatchParams(
        embedding=[1.0, 0.0, 0.0], camera="gate", frame_id=9,
        bbox=[0.1, 0.1, 0.2, 0.3], image_path="/frames/f.ppm", at="1798839000"))
    sighting = known["sighting"]
    assert sighting["person_id"] == person["id"] and sighting["person_name"] == "Alice"
    assert sighting["redacted"] is False and sighting["meta"] == {"unknown": False}
    assert sighting["camera"] == "gate" and sighting["frame_id"] == 9
    assert sighting["bbox"] == [0.1, 0.1, 0.2, 0.3] and sighting["image_path"] == "/frames/f.ppm"
    assert sighting["at"] == 1798839000 and sighting["at_iso"] == "2027-01-01T21:30:00Z"

    unknown = tools.match(services, tools.MatchParams(embedding=[0.0, 1.0, 0.0], camera="gate"))
    us = unknown["sighting"]
    assert us["person_id"] is None and us["person_name"] is None and us["redacted"] is True
    assert us["meta"] == {"unknown": True}
    assert "Alice" not in str(us)


def test_forget_removes_vectors_and_anonymises_only_that_person(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    alice = _enroll(tools, services, name="Alice",
                    embeddings=[[1.0, 0.0, 0.0], [0.9, 0.1, 0.0]])["person"]
    bob = _enroll(tools, services, name="Bob", embeddings=[[0.0, 1.0, 0.0]])["person"]
    tools.match(services, tools.MatchParams(embedding=[1.0, 0.0, 0.0], camera="gate"))
    tools.match(services, tools.MatchParams(embedding=[0.0, 1.0, 0.0], camera="gate"))

    _err(tools.people(services, tools.PeopleParams(action="forget")), "bad_request")
    _err(tools.people(services, tools.PeopleParams(action="forget", person_id=9999)), "not_found")

    result = tools.people(services, tools.PeopleParams(action="forget", person_id=alice["id"]))
    assert result["forgotten"] == alice["id"] and result["samples_removed"] == 2
    assert result["sightings_anonymised"] == 1
    status = tools.status(services)
    assert status["people"] == 1 and status["samples"] == 1
    # Alice's embedding no longer matches anyone; Bob still does
    gone = tools.match(services, tools.MatchParams(embedding=[1.0, 0.0, 0.0]))
    assert gone["matched"] is False
    still = tools.match(services, tools.MatchParams(embedding=[0.0, 1.0, 0.0]))
    assert still["matched"] is True and still["person"]["name"] == "Bob"
    # the anonymised sighting carries no name and is flagged forgotten
    rows = tools.sightings(services, tools.SightingsParams(known=False))["sightings"]
    assert any(r["meta"].get("forgotten") is True and r["redacted"] is True
               and r["person_name"] is None for r in rows)
    # forgetting twice fails cleanly the second time
    _err(tools.people(services, tools.PeopleParams(action="forget", person_id=alice["id"])), "not_found")


def test_sightings_filters(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    alice = _enroll(tools, services, name="Alice")["person"]
    bob = _enroll(tools, services, name="Bob", embeddings=[[0.0, 1.0, 0.0]])["person"]
    tools.match(services, tools.MatchParams(embedding=[1.0, 0.0, 0.0], camera="gate", at="1798839000"))
    tools.match(services, tools.MatchParams(embedding=[0.0, 1.0, 0.0], camera="yard", at="1798839100"))
    tools.match(services, tools.MatchParams(embedding=[0.0, 0.0, 1.0], camera="gate", at="1798839200"))

    def ids(params):
        return [s["id"] for s in tools.sightings(services, params)["sightings"]]

    assert tools.sightings(services, tools.SightingsParams())["count"] == 3
    assert tools.sightings(services, tools.SightingsParams(camera="gate"))["count"] == 2
    assert tools.sightings(services, tools.SightingsParams(person_id=alice["id"]))["count"] == 1
    assert tools.sightings(services, tools.SightingsParams(person_id=bob["id"]))["count"] == 1
    assert tools.sightings(services, tools.SightingsParams(known=True))["count"] == 2
    assert tools.sightings(services, tools.SightingsParams(known=False))["count"] == 1
    assert tools.sightings(services, tools.SightingsParams(since="1798839100"))["count"] == 2
    assert tools.sightings(services, tools.SightingsParams(
        camera="gate", known=False))["count"] == 1
    assert ids(tools.SightingsParams())[0] > ids(tools.SightingsParams())[-1]  # newest first
    assert tools.sightings(services, tools.SightingsParams(limit=1))["count"] == 1
    _err(tools.sightings(services, tools.SightingsParams(since="someday")), "bad_time")


def test_match_validation_and_threshold_clamping(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)
    _enroll(tools, services)
    _err(tools.match(services, tools.MatchParams(
        embedding=[1.0, 0.0, 0.0], bbox=[0.1, 0.2])), "bad_match")
    svc = store.FaceStore(services)
    with pytest.raises(store.FaceError):
        svc.match(embedding=[1.0, 0.0, 0.0], bbox=["x", 0.0, 0.1, 0.1])
    _err(tools.match(services, tools.MatchParams(
        embedding=[1.0, 0.0, 0.0], at="noonish")), "bad_time")
    svc = store.FaceStore(services)
    for bad in ([], [True, False], [math.inf], "nope"):
        with pytest.raises(store.FaceError):
            svc.match(embedding=bad)
    # thresholds clamp into [-1, 1] and the clamped value is reported back
    high = tools.match(services, tools.MatchParams(embedding=[1.0, 0.0, 0.0], threshold=5.0))
    assert high["threshold"] == 1.0 and high["matched"] is True
    low = tools.match(services, tools.MatchParams(embedding=[0.0, 0.0, 1.0], threshold=-5.0))
    assert low["threshold"] == -1.0
    # sightings recorded by the successful matches only (2: high matched, low unknown-at--1)
    assert tools.status(services)["sightings"] == 2

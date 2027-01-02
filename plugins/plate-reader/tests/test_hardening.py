"""Plate Reader hardening: normalization, masking, watchlist semantics, filters (offline)."""
from __future__ import annotations

import shutil
import sqlite3

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices

from plate_reader_test_support import submodule


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def _err(result, reason=None):
    assert isinstance(result, ToolError), result
    if reason is not None:
        assert result.details.get("reason") == reason, result
    return result


def test_normalize_and_mask_helpers():
    store = submodule("store")
    assert store.normalize_plate("abc 123") == "ABC123"
    assert store.normalize_plate("xyz-987") == "XYZ987"
    assert store.normalize_plate(" a.b_1 ") == "AB1"
    assert store.normalize_plate("12") == "12"               # lower bound
    assert store.normalize_plate("ABCDEFGHIJ12") == "ABCDEFGHIJ12"  # upper bound (12)
    for bad in ("", "   ", "!", "A", "ABCDEFGHIJKLM", "---"):
        with pytest.raises(store.PlateError):
            store.normalize_plate(bad)
    assert store.mask_plate("AB") == "**"
    assert store.mask_plate("A12") == "***"
    assert store.mask_plate("A123") == "A1*3"
    assert store.mask_plate("XYZ987") == "XY***7"
    assert store.mask_plate("ABCDEFGHIJ12") == "AB" + "*" * 9 + "2"


def test_watchlist_add_list_update_remove(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    added = tools.watchlist(services, tools.WatchlistParams(
        action="add", plate="def 456", list_type="block", label="Blocked", notes="n1"))
    assert added == {"ok": True, "plate": "DEF456", "list_type": "block"}
    tools.watchlist(services, tools.WatchlistParams(
        action="add", plate="ABC123", list_type="allow"))
    listed = tools.watchlist(services, tools.WatchlistParams(action="list"))
    assert listed["count"] == 2
    assert [i["plate_norm"] for i in listed["items"]] == ["ABC123", "DEF456"]  # ordered
    # re-adding the same plate updates type/label in place (upsert, no duplicate)
    tools.watchlist(services, tools.WatchlistParams(
        action="add", plate="def-456", list_type="watch", label="Now watched"))
    listed = tools.watchlist(services, tools.WatchlistParams(action="list"))
    assert listed["count"] == 2
    moved = [i for i in listed["items"] if i["plate_norm"] == "DEF456"][0]
    assert moved["list_type"] == "watch" and moved["label"] == "Now watched"
    # default list_type is watch
    tools.watchlist(services, tools.WatchlistParams(action="add", plate="GHI789"))
    items = tools.watchlist(services, tools.WatchlistParams(action="list"))["items"]
    assert [i for i in items if i["plate_norm"] == "GHI789"][0]["list_type"] == "watch"
    # removals and their errors
    removed = tools.watchlist(services, tools.WatchlistParams(action="remove", plate="abc-123"))
    assert removed["removed"] == "ABC123"
    _err(tools.watchlist(services, tools.WatchlistParams(action="remove", plate="ABC123")), "not_found")
    _err(tools.watchlist(services, tools.WatchlistParams(action="remove", plate="!")), "bad_plate")
    _err(tools.watchlist(services, tools.WatchlistParams(action="add", plate="x")), "bad_plate")
    # bad list_type: schema rejection via tools, PlateError via the store
    with pytest.raises(Exception):
        tools.WatchlistParams(action="add", plate="ABC123", list_type="blocked")
    store = submodule("store")
    svc = store.PlateStore(services)
    with pytest.raises(store.PlateError):
        svc.watchlist(action="add", plate="ABC123", list_type="blocked")
    with pytest.raises(store.PlateError):
        svc.watchlist(action="shuffle")


def test_allow_list_reveals_plate_but_is_not_a_hit(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)  # hashed mode
    tools.watchlist(services, tools.WatchlistParams(action="add", plate="ALW111", list_type="allow"))
    allowed = tools.record(services, tools.RecordParams(plate="ALW111", camera="gate"))
    assert allowed["watchlist_hit"] is False                    # allow is not a hit
    assert allowed["read"]["plate"] == "ALW111"                  # ...but the value is revealed
    assert allowed["read"]["list_type"] == "allow"
    assert allowed["read"]["matched"]["list_type"] == "allow"
    tools.watchlist(services, tools.WatchlistParams(action="add", plate="BLK222", list_type="block"))
    blocked = tools.record(services, tools.RecordParams(plate="BLK222"))
    assert blocked["watchlist_hit"] is True and blocked["read"]["plate"] == "BLK222"
    hits = tools.reads(services, tools.ReadsParams(watchlist_hit=True))
    assert [r["plate"] for r in hits["reads"]] == ["BLK222"]
    non_hits = tools.reads(services, tools.ReadsParams(watchlist_hit=False))
    assert [r["plate"] for r in non_hits["reads"]] == ["ALW111"]


def test_hashed_masking_and_raw_db_storage(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)
    result = tools.record(services, tools.RecordParams(plate="xyz 987", camera="gate"))
    read = result["read"]
    assert read["plate"] is None and read["plate_display"] == "XY***7"
    assert read["matched"] is None and read["list_type"] == ""
    assert len(read["plate_hash"]) == 24
    assert "XYZ987" not in str(read)
    # the raw column really stores '' (not the normalized plate)
    svc = store.PlateStore(services)
    with sqlite3.connect(str(svc.path)) as con:
        row = con.execute("SELECT plate, plate_masked, plate_hash FROM reads").fetchone()
    assert row[0] == "" and row[1] == "XY***7" and row[2] == read["plate_hash"]
    # short plates mask completely
    short = tools.record(services, tools.RecordParams(plate="A12"))
    assert short["read"]["plate_display"] == "***"
    # adding to the watchlist later does not unmask the historical read...
    tools.watchlist(services, tools.WatchlistParams(action="add", plate="XYZ987", list_type="watch"))
    again = tools.reads(services, tools.ReadsParams(plate="xyz-987"))
    by_id = {r["id"]: r for r in again["reads"]}
    assert by_id[read["id"]]["plate"] is None
    # ...but new reads of the same plate are hits with the value revealed
    fresh = tools.record(services, tools.RecordParams(plate="XYZ987"))
    assert fresh["watchlist_hit"] is True and fresh["read"]["plate"] == "XYZ987"
    # removing from the watchlist makes later reads masked again
    tools.watchlist(services, tools.WatchlistParams(action="remove", plate="XYZ987"))
    masked = tools.record(services, tools.RecordParams(plate="XYZ987"))
    assert masked["watchlist_hit"] is False and masked["read"]["plate"] is None


def test_hash_salt_changes_hashes(tmp_path):
    store = submodule("store")
    one = store.PlateStore(_services(tmp_path / "one"))
    two = store.PlateStore(_services(tmp_path / "two", hash_salt="other-salt"))
    assert one._hash("ABC123") != two._hash("ABC123")
    assert one._hash("ABC123") == one._hash("ABC123")  # deterministic per salt
    assert one._hash("ABC123") != one._hash("ABC124")


def test_record_validation_and_clamping(tmp_path):
    tools = submodule("tools")
    store = submodule("store")
    services = _services(tmp_path)
    _err(tools.record(services, tools.RecordParams(plate="ABC123", bbox=[0.1, 0.2])), "bad_read")
    _err(tools.record(services, tools.RecordParams(plate="ABC123", at=" teatime")), "bad_time")
    svc = store.PlateStore(services)
    with pytest.raises(store.PlateError):
        svc.record_read(plate="ABC123", confidence="high")
    with pytest.raises(store.PlateError):
        svc.record_read(plate="ABC123", bbox=["x", 0, 1, 1])
    # confidence is clamped into [0, 1], jurisdiction upper-cased, fields stored
    hi = tools.record(services, tools.RecordParams(
        plate="HI1000", confidence=1.7, jurisdiction="on-123456789012345",
        bbox=[0.1, 0.2, 0.3, 0.4], frame_id=5, image_path="/f.ppm", at="1798839000"))
    read = hi["read"]
    assert read["confidence"] == 1.0 and read["jurisdiction"] == "ON-1234567890123"
    assert read["bbox"] == [0.1, 0.2, 0.3, 0.4] and read["frame_id"] == 5
    assert read["image_path"] == "/f.ppm" and read["at"] == 1798839000
    assert read["at_iso"] == "2027-01-01T21:30:00Z" and read["source"] == "manual"
    lo = tools.record(services, tools.RecordParams(plate="LO1000", confidence=-0.5))
    assert lo["read"]["confidence"] == 0.0


def test_reads_filters(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    tools.watchlist(services, tools.WatchlistParams(action="add", plate="HIT999", list_type="watch"))
    tools.record(services, tools.RecordParams(plate="AAA111", camera="gate", at="1798839000"))
    tools.record(services, tools.RecordParams(plate="HIT999", camera="yard", at="1798839100"))
    tools.record(services, tools.RecordParams(plate="AAA111", camera="yard", at="1798839200"))

    def plates(params):
        return [r["plate_display"] for r in tools.reads(services, params)["reads"]]

    assert tools.reads(services, tools.ReadsParams())["count"] == 3
    assert plates(tools.ReadsParams(camera="gate")) == ["AA***1"]
    assert plates(tools.ReadsParams(plate="aaa-111")) == ["AA***1", "AA***1"]  # hash match, newest first
    assert plates(tools.ReadsParams(plate="HIT999")) == ["HIT999"]
    assert tools.reads(services, tools.ReadsParams(watchlist_hit=True))["count"] == 1
    assert tools.reads(services, tools.ReadsParams(watchlist_hit=False))["count"] == 2
    assert tools.reads(services, tools.ReadsParams(since="1798839100"))["count"] == 2
    assert tools.reads(services, tools.ReadsParams(until="1798839100"))["count"] == 2
    assert tools.reads(services, tools.ReadsParams(camera="yard", watchlist_hit=False))["count"] == 1
    assert tools.reads(services, tools.ReadsParams(limit=1))["count"] == 1
    assert tools.reads(services, tools.ReadsParams(camera="nowhere"))["count"] == 0
    _err(tools.reads(services, tools.ReadsParams(since="eventually")), "bad_time")
    _err(tools.reads(services, tools.ReadsParams(plate="x")), "bad_plate")


def test_summary_counts_repeats_and_since(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    tools.watchlist(services, tools.WatchlistParams(action="add", plate="HIT999", list_type="watch"))
    tools.watchlist(services, tools.WatchlistParams(action="add", plate="ALW111", list_type="allow"))
    tools.record(services, tools.RecordParams(plate="AAA111", camera="gate", at="1798839000"))
    tools.record(services, tools.RecordParams(plate="aaa-111", camera="gate", at="1798839060"))
    tools.record(services, tools.RecordParams(plate="HIT999", camera="yard", at="1798839100"))
    tools.record(services, tools.RecordParams(plate="HIT999", camera="yard", at="1798839160"))
    tools.record(services, tools.RecordParams(plate="ALW111", camera="yard", at="1798839220"))

    summary = tools.summary(services, tools.SummaryParams())
    assert summary["total"] == 5 and summary["unique_plates"] == 3
    assert summary["watchlist_hits"] == 2  # watch only; the allow read is not a hit
    assert summary["by_camera"] == {"gate": 2, "yard": 3}
    repeats = {r["plate_hash"] for r in summary["repeats"]}
    assert len(repeats) == 2 and all(r["count"] == 2 for r in summary["repeats"])
    assert summary["last_at"] == "2027-01-01T21:33:40Z"
    since = tools.summary(services, tools.SummaryParams(since="1798839100"))
    assert since["total"] == 3 and since["unique_plates"] == 2 and since["watchlist_hits"] == 2
    assert since["by_camera"] == {"yard": 3}

    empty = _services(tmp_path / "empty")
    blank = tools.summary(empty, tools.SummaryParams())
    assert blank["total"] == 0 and blank["unique_plates"] == 0 and blank["watchlist_hits"] == 0
    assert blank["repeats"] == [] and blank["by_camera"] == {} and blank["last_at"] is None


def test_detect_manual_dedupes_and_ignores_frame_path(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, store_mode="plain")
    result = tools.detect(services, tools.DetectParams(
        plates=["abc 123", "ABC-123", "xyz987"], camera="gate", confidence=0.8))
    assert result["stored"] == 2  # duplicate normalized plate stored once
    assert [r["plate"] for r in result["reads"]] == ["ABC123", "XYZ987"]
    assert all(r["confidence"] == 0.8 and r["source"] == "manual" for r in result["reads"])
    # manual plates win over a (bogus) frame path and leave image_path empty
    with_frame = tools.detect(services, tools.DetectParams(
        plates=["MAN555"], frame_path=str(tmp_path / "missing.jpg")))
    assert with_frame["stored"] == 1 and with_frame["reads"][0]["image_path"] == ""
    # an invalid manual plate rejects the whole call before anything is stored
    before = tools.status(services)["reads"]
    _err(tools.detect(services, tools.DetectParams(plates=["OK1234", "!"])), "bad_plate")
    assert tools.status(services)["reads"] == before
    # neither plates nor frame -> error; missing frame file -> error
    _err(tools.detect(services, tools.DetectParams(camera="gate")), "bad_request")
    _err(tools.detect(services, tools.DetectParams(frame_path=str(tmp_path / "missing.jpg"))), "not_found")


def test_detect_ocr_degrades_without_tesseract(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path, tesseract_path="/nonexistent/tesseract-nope-xyz")
    frame = tmp_path / "plate.ppm"
    frame.write_bytes(b"P6\n4 4\n255\n" + bytes(48))
    _err(tools.detect(services, tools.DetectParams(frame_path=str(frame))), "ocr_missing")
    assert tools.status(services)["reads"] == 0


def test_status_fields(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    status = tools.status(services)
    assert status["store_mode"] == "hashed" and status["reads"] == 0 and status["watchlist"] == 0
    assert status["tesseract_path"] == "tesseract"
    assert status["tesseract_found"] == (shutil.which("tesseract") is not None)
    tools.watchlist(services, tools.WatchlistParams(action="add", plate="ABC123"))
    tools.record(services, tools.RecordParams(plate="ABC123"))
    status = tools.status(services)
    assert status["reads"] == 1 and status["watchlist"] == 1 and status["db"].endswith("plates.db")
    plain = _services(tmp_path / "plain", store_mode="plain")
    assert tools.status(plain)["store_mode"] == "plain"

"""Plate Reader: hashed storage, watchlist hits, queries and manual detection (offline)."""
from __future__ import annotations

import sqlite3

import pytest
from hermes_sdk import ToolError
from hermes_sdk.testing import FakeServices

from plate_reader_test_support import ROOT, load_package, submodule


def _services(tmp_path, **settings):
    return FakeServices(profile_home=tmp_path, settings=settings).to_services()


def test_manifest_and_tool_declarations():
    module = load_package()
    names = sorted(tool.name for tool in module.plugin.tools)
    assert names == sorted(["plate_record", "plate_detect", "plate_reads", "plate_summary",
                            "plate_watchlist", "plate_status"])
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    for name in names:
        assert f"  - {name}" in text
    assert "name: plate-reader" in text and "manifest_version: 2" in text


def test_hashed_by_default_and_watchlist_hit(tmp_path):
    tools = submodule("tools")
    services = _services(tmp_path)
    watch = tools.watchlist(services, tools.WatchlistParams(
        action="add", plate="abc 123", list_type="watch", label="Visitor"))
    assert watch["plate"] == "ABC123" and watch["list_type"] == "watch"
    unknown = tools.record(services, tools.RecordParams(plate="xyz-987", camera="north-gate"))
    read = unknown["read"]
    assert unknown["watchlist_hit"] is False
    assert read["plate"] is None and read["plate"] == None  # noqa: E711
    assert read["plate_display"] == "XY***7" and len(read["plate_hash"]) == 24
    assert "XYZ987" not in str(read)
    hit = tools.record(services, tools.RecordParams(plate="ABC123", camera="north-gate"))
    assert hit["watchlist_hit"] is True
    assert hit["read"]["plate"] == "ABC123" and hit["read"]["list_type"] == "watch"
    assert hit["read"]["matched"]["label"] == "Visitor"
    by_plate = tools.reads(services, tools.ReadsParams(plate="xyz 987"))
    assert by_plate["count"] == 1 and by_plate["reads"][0]["id"] == read["id"]
    listed = tools.reads(services, tools.ReadsParams(watchlist_hit=True))
    assert listed["count"] == 1
    summary = tools.summary(services, tools.SummaryParams())
    assert summary["total"] == 2 and summary["unique_plates"] == 2 and summary["watchlist_hits"] == 1
    removed = tools.watchlist(services, tools.WatchlistParams(action="remove", plate="ABC123"))
    assert removed["removed"] == "ABC123"
    assert isinstance(tools.record(services, tools.RecordParams(plate="!!")), ToolError)
    with pytest.raises(Exception):
        tools.watchlist(services, tools.WatchlistParams(action="add", plate="ABC123", list_type="blocked"))


def test_plain_mode_and_manual_detect_and_missing_file(tmp_path):
    services = _services(tmp_path, store_mode="plain")
    tools = submodule("tools")
    result = tools.record(services, tools.RecordParams(plate="zzz 999"))
    assert result["read"]["plate"] == "ZZZ999"
    detected = tools.detect(services, tools.DetectParams(plates=["abc 123", "qwe-456"], camera="gate"))
    assert detected["stored"] == 2
    assert [r["plate"] for r in detected["reads"]] == ["ABC123", "QWE456"]
    assert isinstance(tools.detect(services, tools.DetectParams(frame_path=str(tmp_path / "missing.jpg"))), ToolError)
    status = tools.status(services)
    assert status["store_mode"] == "plain" and status["reads"] == 3


def test_tesseract_ocr_from_generated_image(tmp_path):
    import shutil
    import subprocess
    if not all(shutil.which(binary) for binary in ("pbmtext", "pnmscale", "tesseract")):
        pytest.skip("local OCR image tools unavailable")
    raw = tmp_path / "raw.pbm"
    big = tmp_path / "plate.pbm"
    with raw.open("wb") as handle:
        subprocess.run(["pbmtext", "-builtin", "fixed", "ABC123"], stdout=handle, check=True)
    with big.open("wb") as handle:
        subprocess.run(["pnmscale", "4", str(raw)], stdout=handle, check=True)
    tools = submodule("tools")
    services = _services(tmp_path, store_mode="plain")
    result = tools.detect(services, tools.DetectParams(frame_path=str(big), camera="ocr-test"))
    assert result["stored"] >= 1
    assert "ABC123" in [read["plate"] for read in result["reads"]]

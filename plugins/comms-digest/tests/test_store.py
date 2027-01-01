"""Offline tests for the saved-digest store (allocate, save, prune, latest fallback)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from conftest import inbox_file, submodule
from hermes_sdk.testing import FakeServices

CLOCK = datetime(2027, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def _modules():
    return submodule("store"), submodule("digest")


def test_allocate_id_increments_on_collision(tmp_path):
    store, _ = _modules()
    root = tmp_path / "digests"
    root.mkdir()
    assert store.allocate_id(root, CLOCK) == "20270101-120000"
    (root / "20270101-120000").mkdir()
    assert store.allocate_id(root, CLOCK) == "20270101-120000-2"
    (root / "20270101-120000-2").mkdir()
    assert store.allocate_id(root, CLOCK) == "20270101-120000-3"


def test_write_json_is_atomic_and_leaves_no_tmp(tmp_path):
    store, _ = _modules()
    target = tmp_path / "deep" / "nested" / "data.json"
    store.write_json(target, {"b": 1, "a": "é"})
    assert json.loads(target.read_text(encoding="utf-8")) == {"b": 1, "a": "é"}
    assert not (target.parent / "data.json.tmp").exists()


def test_save_writes_record_doc_and_latest_and_reads_back(tmp_path):
    store, digest = _modules()
    fake = FakeServices(profile_home=tmp_path)
    try:
        services = fake.to_services()
        out = digest.write_digest(
            services,
            inputs=[str(inbox_file("notes-standup-2026-12-31.md"))],
            fmt="markdown",
            since="2026-12-31",
            until="2026-12-31",
            title="Standup digest",
            clock=CLOCK,
        )
        assert out["id"] == "20270101-120000"
        root = Path(fake.data_dir) / "digests"
        saved_dir = root / out["id"]
        assert (saved_dir / "digest.json").is_file()
        assert (saved_dir / "saved.json").is_file()
        assert (root / "latest.json").is_file()
        assert Path(out["path"]) == saved_dir / "digest.md"
        record = json.loads((saved_dir / "saved.json").read_text(encoding="utf-8"))
        assert record["schema"] == "eva.comms-digest-saved/1"
        assert record["id"] == "20270101-120000"
        assert record["saved_at"] == "2027-01-01T12:00:00Z"
        assert record["title"] == "Standup digest" and record["format"] == "markdown"
        assert record["path"] == str(saved_dir / "digest.md")
        assert record["bytes"] == len(record["content"].encode("utf-8"))
        assert record["generated_at"] == "2027-01-01T12:00:00Z"
        assert record["digest_path"] == str(saved_dir / "digest.json")
        assert record["markdown"].startswith("# Standup digest")
        assert record["content"] == record["markdown"]
        assert record["counts"]["events"] == 2
        assert record["window"]["since_date"] == "2026-12-31"
        assert json.loads((root / "latest.json").read_text(encoding="utf-8")) == record
        doc = json.loads((saved_dir / "digest.json").read_text(encoding="utf-8"))
        assert doc["schema"] == "eva.comms-digest/1" and doc["title"] == "Standup digest"

        latest = digest.latest_digest(services)
        assert latest["found"] is True and latest["id"] == out["id"]
        assert latest["digest"]["schema"] == "eva.comms-digest/1"
        assert latest["latest_path"] == str(root / "latest.json")
    finally:
        fake.dispose()


def test_load_latest_falls_back_when_pointer_is_gone_or_broken(tmp_path):
    store, digest = _modules()
    fake = FakeServices(profile_home=tmp_path)
    try:
        services = fake.to_services()
        first = digest.write_digest(
            services, inputs=[str(inbox_file("notes-standup-2026-12-31.md"))], fmt="markdown",
            since="2026-12-31", until="2026-12-31", title="First", clock=CLOCK,
        )
        second = digest.write_digest(
            services, inputs=[str(inbox_file("telegram-export.json"))], fmt="html",
            since="2026-12-31", until="2026-12-31", title="Second", clock=CLOCK,
        )
        root = Path(fake.data_dir) / "digests"
        assert second["id"] == first["id"] + "-2"
        assert digest.latest_digest(services)["id"] == second["id"]

        (root / "latest.json").unlink()
        fallback = digest.latest_digest(services)
        assert fallback["found"] is True and fallback["id"] == second["id"]
        assert fallback["digest"]["title"] == "Second"

        (root / "latest.json").write_text("{broken", encoding="utf-8")
        fallback2 = digest.latest_digest(services)
        assert fallback2["found"] is True and fallback2["id"] == second["id"]

        (root / second["id"] / "saved.json").unlink()
        fallback3 = digest.latest_digest(services)
        assert fallback3["found"] is True and fallback3["id"] == first["id"]
        assert fallback3["digest"]["title"] == "First"

        (root / first["id"] / "saved.json").unlink()
        none_left = digest.latest_digest(services)
        assert none_left["found"] is False and "No saved digest yet" in none_left["message"]
    finally:
        fake.dispose()


def test_load_latest_without_a_digests_folder(tmp_path):
    store, digest = _modules()
    fake = FakeServices(profile_home=tmp_path)
    try:
        record = store.load_latest(fake.to_services())
    finally:
        fake.dispose()
    assert record["found"] is False and "No saved digest yet" in record["message"]


def test_prune_keeps_newest_and_ignores_unrelated_entries(tmp_path):
    store, _ = _modules()
    root = tmp_path / "digests"
    root.mkdir()
    for stamp in ("20260101-000000", "20260101-000001", "20260101-000002", "20260101-000003"):
        (root / stamp).mkdir()
        (root / stamp / "saved.json").write_text("{}", encoding="utf-8")
    (root / "notes").mkdir()
    (root / "not-an-id").write_text("keep", encoding="utf-8")
    (root / "latest.json").write_text("{}", encoding="utf-8")

    store.prune(root, keep=2)
    assert sorted(path.name for path in root.iterdir()) == [
        "20260101-000002", "20260101-000003", "latest.json", "not-an-id", "notes",
    ]
    assert (root / "notes" / "saved.json").exists() is False
    assert (root / "not-an-id").read_text(encoding="utf-8") == "keep"


def test_save_prunes_beyond_max_saved(tmp_path, monkeypatch):
    store, digest = _modules()
    monkeypatch.setattr(store, "MAX_SAVED", 2)
    fake = FakeServices(profile_home=tmp_path)
    clock = CLOCK
    try:
        services = fake.to_services()
        ids = []
        for index, name in enumerate(
            ("notes-standup-2026-12-31.md", "telegram-export.json", "irc-ops-export.json")
        ):
            out = digest.write_digest(
                services,
                inputs=[str(inbox_file(name))],
                fmt="text",
                since="2026-12-31",
                until="2026-12-31",
                title=f"Run {index}",
                clock=clock,
            )
            ids.append(out["id"])
        root = Path(fake.data_dir) / "digests"
        saved = sorted(path.name for path in root.iterdir() if path.is_dir())
        assert len(saved) == 2
        assert ids[0] not in saved and ids[1] in saved and ids[2] in saved
        latest = digest.latest_digest(services)
        assert latest["id"] == ids[2] and latest["title"] == "Run 2"
    finally:
        fake.dispose()
"""Blackboard: notes, dedupe by normalised text, FTS5 search with LIKE fallback, filters."""

from __future__ import annotations

from hermes_sdk import ToolError

from conftest import T0, T1, T2, T3, T5, submodule, work

NOTES = [
    ("Compost pilot cuts waste: food waste down forty percent", ["evidence"], "gather", "finding:waste"),
    ("Waste collection schedule shifts to Mondays", ["logistics"], None, None),
    ("Compost bin locations for every depot", ["evidence", "logistics"], None, "finding:bins"),
]


def _error(result) -> ToolError:
    assert isinstance(result, ToolError), result
    return result


def _seed(host, swarm):
    ids = []
    for index, (text, tags, task_id, key) in enumerate(NOTES):
        args = {"swarm_id": swarm, "text": text, "tags": tags, "now": f"2027-01-04T09:0{index + 1}:00Z"}
        if task_id:
            args["task_id"] = task_id
        if key:
            args["key"] = key
        ids.append(host.call_tool("swarm_note", args)["id"])
    return ids


def test_add_note_and_dedupe_by_normalised_text(host, swarm):
    first = host.call_tool("swarm_note", {"swarm_id": swarm, "text": "Council wants cost per household",
                                          "tags": ["Scope"], "key": "scope:cost", "now": T1})
    assert first["id"] == "note-0001" and first["duplicate"] is False and first["created"] is True
    assert first["tags"] == ["scope"] and first["key"] == "scope:cost"
    assert first["created_at"] == T1
    again = host.call_tool("swarm_note", {
        "swarm_id": swarm, "text": "  COUNCIL   wants cost per\nhousehold ", "now": T2,
    })
    assert again["id"] == "note-0001" and again["duplicate"] is True and again["created"] is False
    assert again["tags"] == ["scope"] and again["key"] == "scope:cost"
    second = host.call_tool("swarm_note", {"swarm_id": swarm, "text": "Different point", "now": T2})
    assert second["id"] == "note-0002" and second["duplicate"] is False
    search = host.call_tool("swarm_notes", {"swarm_id": swarm})
    assert search["total_notes"] == 2 and search["count"] == 2 and search["mode"] == "filter"
    assert [note["id"] for note in search["notes"]] == ["note-0002", "note-0001"]


def test_note_validation_and_unknown_ids(host, swarm):
    error = _error(host.call_tool("swarm_note", {"swarm_id": swarm, "text": "  ", "now": T1}))
    assert error.details["reason"] == "validation_error"
    error = _error(host.call_tool("swarm_note", {"swarm_id": swarm, "text": "x" * 4001, "now": T1}))
    assert error.details["reason"] == "validation_error" and "too long" in error.message
    error = _error(host.call_tool("swarm_note", {"swarm_id": swarm, "text": "ok", "task_id": "ghost", "now": T1}))
    assert error.details["reason"] == "not_found" and error.details["task_id"] == "ghost"
    error = _error(host.call_tool("swarm_note", {"swarm_id": swarm, "text": "ok", "tags": [f"t{i}" for i in range(13)], "now": T1}))
    assert error.details["reason"] == "validation_error" and "at most 12 tags" in error.message


def test_note_tags_are_cleaned(host, swarm):
    result = host.call_tool("swarm_note", {
        "swarm_id": swarm, "text": "Tag hygiene", "tags": ["Evidence", " risk ", "evidence", "two words"], "now": T1,
    })
    assert result["tags"] == ["evidence", "risk", "two-words"]


def test_search_fts_or_like_returns_matching_notes(host, swarm):
    _seed(host, swarm)
    db = submodule("db")
    with db.session(host.services.data_dir) as conn:
        fts = db.fts_enabled(conn)
    result = host.call_tool("swarm_notes", {"swarm_id": swarm, "query": "compost waste"})
    assert result["mode"] == ("fts5" if fts else "like")
    assert [note["text"] for note in result["notes"]] == [NOTES[0][0]]
    assert result["notes"][0]["score"] >= 0 and result["total_notes"] == 3  # bm25 can be 0 on a tiny table
    single = host.call_tool("swarm_notes", {"swarm_id": swarm, "query": "compost"})
    assert {note["text"] for note in single["notes"]} == {NOTES[0][0], NOTES[2][0]}
    assert all("score" in note for note in single["notes"])
    prefix = host.call_tool("swarm_notes", {"swarm_id": swarm, "query": "locat"})
    assert [note["text"] for note in prefix["notes"]] == [NOTES[2][0]]
    nothing = host.call_tool("swarm_notes", {"swarm_id": swarm, "query": "zebra"})
    assert nothing["count"] == 0 and nothing["notes"] == []


def test_search_fallback_like_when_fts_is_disabled(host, swarm):
    ids = _seed(host, swarm)
    db = submodule("db")
    with db.session(host.services.data_dir) as conn:
        db.set_fts(conn, False)
    result = host.call_tool("swarm_notes", {"swarm_id": swarm, "query": "waste"})
    assert result["mode"] == "like"
    assert [note["id"] for note in result["notes"]] == [ids[0], ids[1]]  # two hits (+ key bonus) beat one
    assert result["notes"][0]["score"] == 4.0 and result["notes"][1]["score"] == 1.0
    keyed = host.call_tool("swarm_notes", {"swarm_id": swarm, "query": "finding"})
    assert {note["id"] for note in keyed["notes"]} == {ids[0], ids[2]}  # keys are searchable too
    added = host.call_tool("swarm_note", {"swarm_id": swarm, "text": "Waste audit notes", "now": T5})
    after = host.call_tool("swarm_notes", {"swarm_id": swarm, "query": "waste audit"})
    assert after["mode"] == "like" and [note["id"] for note in after["notes"]] == [added["id"]]


def test_search_without_tokens_is_filter_only(host, swarm):
    ids = _seed(host, swarm)
    result = host.call_tool("swarm_notes", {"swarm_id": swarm, "query": "!!!"})
    assert result["mode"] == "filter" and result["count"] == 3
    assert [note["id"] for note in result["notes"]] == list(reversed(ids))
    assert all("score" not in note for note in result["notes"])


def test_search_filters_by_tags_task_and_key(host, swarm):
    ids = _seed(host, swarm)
    evidence = host.call_tool("swarm_notes", {"swarm_id": swarm, "tags": ["evidence"]})
    assert [note["id"] for note in evidence["notes"]] == [ids[2], ids[0]]
    both = host.call_tool("swarm_notes", {"swarm_id": swarm, "tags": ["evidence", "logistics"]})
    assert [note["id"] for note in both["notes"]] == [ids[2]]
    by_task = host.call_tool("swarm_notes", {"swarm_id": swarm, "task_id": "gather"})
    assert [note["id"] for note in by_task["notes"]] == [ids[0]]
    by_key = host.call_tool("swarm_notes", {"swarm_id": swarm, "key": "finding:bins"})
    assert [note["id"] for note in by_key["notes"]] == [ids[2]]
    combined = host.call_tool("swarm_notes", {"swarm_id": swarm, "query": "waste", "tags": ["logistics"],
                                              "task_id": "gather"})
    assert combined["count"] == 0
    limited = host.call_tool("swarm_notes", {"swarm_id": swarm, "tags": ["evidence"], "limit": 1})
    assert limited["count"] == 1 and limited["total_notes"] == 3


def test_search_limit_validation(host, swarm):
    from hermes_sdk.tools import ArgumentError
    import pytest

    with pytest.raises(ArgumentError):
        host.call_tool("swarm_notes", {"swarm_id": swarm, "limit": 0})
    with pytest.raises(ArgumentError):
        host.call_tool("swarm_notes", {"swarm_id": swarm, "limit": 500})


def test_task_linked_notes_reach_claim_and_next_briefs(host, swarm):
    work(host, "frame", "lead", "Research questions listed", at=T1)
    host.call_tool("swarm_note", {"swarm_id": swarm, "text": "Ask about collection frequency",
                                  "task_id": "gather", "now": T2})
    host.call_tool("swarm_note", {"swarm_id": swarm, "text": "Tag only note", "tags": ["gather"], "now": T2})
    host.call_tool("swarm_note", {"swarm_id": swarm, "text": "Unrelated note", "now": T2})
    nxt = host.call_tool("swarm_next", {"swarm_id": swarm, "now": T2})
    texts = sorted(note["text"] for note in nxt["tasks"][0]["notes"])
    assert texts == ["Ask about collection frequency", "Tag only note"]
    claimed = host.call_tool("swarm_claim", {"task_id": "gather", "agent": "scout", "now": T2})
    assert sorted(note["text"] for note in claimed["brief"]["notes"]) == texts


def test_re_enabling_fts_reindexes_notes_written_during_fallback(host, swarm):
    db = submodule("db")
    with db.session(host.services.data_dir) as conn:
        db.set_fts(conn, False)
    first = host.call_tool("swarm_note", {"swarm_id": swarm, "text": "Alpha compost note", "now": T1})
    with db.session(host.services.data_dir) as conn:
        db.set_fts(conn, True)
    second = host.call_tool("swarm_note", {"swarm_id": swarm, "text": "Beta compost note", "now": T2})
    result = host.call_tool("swarm_notes", {"swarm_id": swarm, "query": "compost"})
    assert result["mode"] in ("fts5", "like")
    assert {note["id"] for note in result["notes"]} == {first["id"], second["id"]}

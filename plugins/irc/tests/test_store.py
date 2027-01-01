"""Local SQLite ring buffer and channel/status store tests."""

from __future__ import annotations

from eva_irc_plugin.irc_store import COUNTER_KEYS, IrcStore, default_status


class TestMessages:
    def test_insert_and_recent_oldest_first(self, tmp_path):
        store = IrcStore(tmp_path)
        store.add_message("#test", "alice", "message", "one")
        store.add_message("#test", "bob", "message", "two")
        rows = store.recent("#test", 10)
        assert [row["text"] for row in rows] == ["one", "two"]
        assert rows[0]["channel"] == "#test" and rows[0]["nick"] == "alice"
        assert rows[0]["kind"] == "message" and rows[0]["ts"].endswith("Z")

    def test_ring_buffer_prunes_per_channel(self, tmp_path):
        store = IrcStore(tmp_path, history_limit=3)
        for index in range(6):
            store.add_message("#test", "alice", "message", f"m{index}")
        for index in range(2):
            store.add_message("#other", "bob", "message", f"o{index}")
        rows = store.recent("#test", 50)
        assert [row["text"] for row in rows] == ["m3", "m4", "m5"]
        assert [row["text"] for row in store.recent("#other", 50)] == ["o0", "o1"]

    def test_recent_without_channel_mixes_and_limits(self, tmp_path):
        store = IrcStore(tmp_path)
        store.add_message("#a", "alice", "message", "1")
        store.add_message("#b", "bob", "message", "2")
        store.add_message("#a", "alice", "message", "3")
        rows = store.recent(None, 2)
        assert [row["text"] for row in rows] == ["2", "3"]

    def test_history_limit_clamps(self, tmp_path):
        store = IrcStore(tmp_path, history_limit=0)
        assert store.history_limit == 1
        store = IrcStore(tmp_path, history_limit=99999)
        assert store.history_limit == 2000

    def test_increments_update_counters_in_the_same_call(self, tmp_path):
        store = IrcStore(tmp_path)
        store.add_message("#a", "alice", "message", "hi", increments={"seen": 1, "dropped_allowlist": 2})
        status = store.status()
        assert status["counts"]["seen"] == 1
        assert status["counts"]["dropped_allowlist"] == 2
        assert set(status["counts"]) == set(COUNTER_KEYS)

    def test_long_fields_are_capped(self, tmp_path):
        store = IrcStore(tmp_path)
        store.add_message("#a" * 200, "n" * 200, "k" * 100, "x" * 10000)
        row = store.recent(None, 1)[0]
        assert len(row["channel"]) <= 128
        assert len(row["nick"]) <= 64
        assert len(row["kind"]) <= 16
        assert len(row["text"]) <= 4096

    def test_persists_across_instances(self, tmp_path):
        IrcStore(tmp_path).add_message("#a", "alice", "message", "persisted")
        rows = IrcStore(tmp_path).recent("#a", 5)
        assert rows and rows[0]["text"] == "persisted"


class TestStatus:
    def test_defaults(self, tmp_path):
        store = IrcStore(tmp_path)
        status = store.status()
        assert status == default_status()
        assert status["connected"] is False
        assert status["counts"]["seen"] == 0

    def test_update_and_bump(self, tmp_path):
        store = IrcStore(tmp_path)
        store.update_status(connected=True, nick="eva", server="irc.example.org", port=6697)
        store.bump(seen=3, sent=2)
        store.bump(seen=1)
        status = IrcStore(tmp_path).status()
        assert status["connected"] is True
        assert status["nick"] == "eva" and status["server"] == "irc.example.org"
        assert status["counts"]["seen"] == 4 and status["counts"]["sent"] == 2
        assert status["updated_at"]

    def test_unknown_counter_is_ignored(self, tmp_path):
        store = IrcStore(tmp_path)
        store.bump(nonsense=5, seen=1)
        status = store.status()
        assert status["counts"]["seen"] == 1
        assert "nonsense" not in status["counts"]


class TestChannels:
    def test_set_channel_partial_updates(self, tmp_path):
        store = IrcStore(tmp_path)
        store.set_channel("#test", configured=True)
        store.set_channel("#test", joined=True, topic="Hello topic")
        row = store.channels()[0]
        assert row["name"] == "#test"
        assert row["configured"] is True and row["joined"] is True
        assert row["topic"] == "Hello topic"
        store.set_channel("#test", joined=False)
        row = store.channels()[0]
        assert row["joined"] is False and row["configured"] is True
        assert row["topic"] == "Hello topic"

    def test_members_add_remove_rename_and_quit(self, tmp_path):
        store = IrcStore(tmp_path)
        store.set_channel("#a", members=["eva", "alice"])
        store.set_channel("#b", members=["eva", "alice"])
        store.add_member("#a", "bob")
        store.add_member("#a", "bob")  # idempotent
        assert store.channels()[0]["members"] == ["eva", "alice", "bob"]
        store.rename_member("alice", "alice_")
        by_name = {row["name"]: row for row in store.channels()}
        assert by_name["#a"]["members"] == ["eva", "alice_", "bob"]
        assert by_name["#b"]["members"] == ["eva", "alice_"]
        store.remove_member("#a", "bob")
        assert by_name["#b"]["members"] == ["eva", "alice_"]
        store.remove_member_everywhere("alice_")
        by_name = {row["name"]: row for row in store.channels()}
        assert by_name["#a"]["members"] == ["eva"]
        assert by_name["#b"]["members"] == ["eva"]

    def test_names_reply_replaces_members(self, tmp_path):
        store = IrcStore(tmp_path)
        store.set_channel("#a", members=["old"])
        store.set_channel("#a", members=["eva", "alice", "bob"])
        assert store.channels()[0]["members"] == ["eva", "alice", "bob"]

    def test_channels_sorted_and_persisted(self, tmp_path):
        store = IrcStore(tmp_path)
        store.set_channel("#zeta", joined=True)
        store.set_channel("#alpha", joined=True)
        rows = IrcStore(tmp_path).channels()
        assert [row["name"] for row in rows] == ["#alpha", "#zeta"]
        assert all(row["joined"] is True for row in rows)


class TestCorruptionRecovery:
    def test_corrupt_state_file_is_moved_aside_and_recreated(self, tmp_path):
        path = tmp_path / "irc_state.sqlite3"
        path.write_bytes(b"this is not a sqlite database\x00\x01garbage" * 100)
        store = IrcStore(tmp_path)
        store.add_message("#a", "alice", "message", "fresh")
        assert store.recent("#a", 5)[0]["text"] == "fresh"
        aside = list(tmp_path.glob("irc_state.sqlite3.corrupt-*"))
        assert len(aside) == 1
        assert aside[0].read_bytes().startswith(b"this is not a sqlite database")

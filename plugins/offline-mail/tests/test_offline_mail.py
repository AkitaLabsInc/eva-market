"""Behavioural tests built on archives assembled as real mail programs leave them.

The tree built here mixes three layouts: a desktop profile folder holding
extensionless mbox files beside index files and a ``.sbd`` subfolder, a
downloaded export mbox carrying Gmail-style labels, and Maildirs in both a
nested layout and the dotted layout used by servers.  Message bodies cover
quoted-printable text, raw 8-bit headers, an HTML-only bulletin with a
script, a multipart message with attachments, an unknown charset, a missing
date, and body lines that merely look like mbox separators.

Everything is exercised through the SDK test host; no network or subprocess
is involved.  Setting ``OFFLINE_MAIL_REAL`` to archive paths separated by
the OS path separator adds the same checks against real mail.
"""
import base64
import hashlib
import json
import os
import socket
from pathlib import Path

import pytest

from hermes_sdk import ToolError
from hermes_sdk.testing import FakePolicy, FakeServices, TestHost
from hermes_sdk.tools import ArgumentError

from conftest import PLUGIN_ID, PLUGIN_ROOT, import_plugin

PDF_BYTES = b"%PDF-1.4\n" + bytes(range(256)) * 4
PNG_BYTES = b"\x89PNG" + b"0" * 60


def build_message(
    *,
    sender: bytes,
    recipient: bytes,
    subject: bytes,
    sent: bytes | None,
    head_id: bytes,
    body: bytes = b"",
    cc: bytes | None = None,
    extra_headers: tuple[bytes, ...] = (),
    transfer_encoding: bytes | None = None,
    content_type: bytes = b'Content-Type: text/plain; charset="us-ascii"',
) -> bytes:
    lines = [b"From: " + sender, b"To: " + recipient]
    if cc:
        lines.append(b"Cc: " + cc)
    lines.append(b"Subject: " + subject)
    if sent:
        lines.append(b"Date: " + sent)
    lines.append(b"Message-ID: " + head_id)
    lines.append(b"MIME-Version: 1.0")
    lines.extend(extra_headers)
    if transfer_encoding:
        lines.append(b"Content-Transfer-Encoding: " + transfer_encoding)
    lines.append(content_type)
    return b"\n".join(lines) + b"\n\n" + body


FIELD_NOTES = build_message(
    sender=b"Robin Ellis <robin@example.org>",
    recipient=b"Priya Nair <priya@example.org>",
    cc=b'"Okafor, Sam" <sam@example.org>',
    subject=b"Field notes on the tidal gauge",
    sent=b"Mon, 01 Jan 2024 09:30:00 +0000",
    head_id=b"<field-notes-1@example.org>",
    body=b"Priya,\n\nThe gauge recorded a steady rise all morning.\n\n"
    b"From then on the readings go in the blue folder.\n"
    b">From Sam's earlier note: the spare chart is ready.\n\nRobin\n",
)

REPLY = build_message(
    sender=b"Priya Nair <priya@example.org>",
    recipient=b"Robin Ellis <robin@example.org>",
    subject=b"Re: Field notes on the tidal gauge",
    sent=b"Tue, 02 Jan 2024 18:05:00 +0100",
    head_id=b"<field-notes-2@example.org>",
    extra_headers=(b"In-Reply-To: <field-notes-1@example.org>",),
    body=b"Robin,\n\nSteady is good news. The chart copy is enclosed.\n\nPriya\n",
)

QP_MESSAGE = build_message(
    sender=b"=?utf-8?q?Ren=C3=A9e_=C3=85kerman?= <renee@example.se>",
    recipient=b"robin@example.org",
    subject=b"=?utf-8?q?Fika_i_Uppsala?=",
    sent=b"Wed, 10 Jan 2024 12:00:00 +0000",
    head_id=b"<fika@example.se>",
    transfer_encoding=b"quoted-printable",
    content_type=b'Content-Type: text/plain; charset="utf-8"',
    body=b"Hej Robin,\n\nFikat p=C3=A5 torget st=C3=A4nger =C3=B6ppet till "
    b"torsdag.\n",
)

RAW_8BIT = build_message(
    sender="Greta Weiß <greta@example.de>".encode(),
    recipient=b"robin@example.org",
    subject="Grüße aus Bremen".encode(),
    sent=b"Thu, 11 Jan 2024 07:15:00 +0100",
    head_id=b"<bremen@example.de>",
    content_type=b'Content-Type: text/plain; charset="utf-8"\nContent-Transfer-Encoding: 8bit',
    body="Viele Grüße von der Weser.\n".encode(),
)

HTML_ONLY = build_message(
    sender=b"Harbour Office <bulletin@example.org>",
    recipient=b"robin@example.org",
    subject=b"Harbour bulletin",
    sent=b"Fri, 12 Jan 2024 06:00:00 +0000",
    head_id=b"<bulletin@example.org>",
    content_type=b'Content-Type: text/html; charset="utf-8"',
    body=b"<html><head><title>ignore me</title><style>.x{color:red}</style></head>"
    b"<body><h1>Weekend tides</h1><p>The <b>harbour steps</b> reopen on "
    b"Saturday.</p><script>annoying()</script><ul><li>Swim markers</li>"
    b"<li>Night sailing</li></ul></body></html>\n",
)

ATTACHED = build_message(
    sender=b"Priya Nair <priya@example.org>",
    recipient=b"robin@example.org",
    subject=b"Chart drawings",
    sent=b"Sat, 13 Jan 2024 10:00:00 +0000",
    head_id=b"<chart@example.org>",
    content_type=b'Content-Type: multipart/mixed; boundary="CHART"',
    body=b"--CHART\nContent-Type: multipart/alternative; boundary=\"ALT\"\n\n"
    b"--ALT\nContent-Type: text/plain; charset=us-ascii\n\n"
    b"The harbour chart is attached.\n"
    b"--ALT\nContent-Type: text/html; charset=us-ascii\n\n"
    b"<p>The harbour <i>chart</i> is attached.</p>\n"
    b"--ALT--\n"
    b"--CHART\nContent-Type: application/pdf; name=\"harbour-chart.pdf\"\n"
    b"Content-Disposition: attachment; filename=\"harbour-chart.pdf\"\n"
    b"Content-Transfer-Encoding: base64\n\n" + base64.encodebytes(PDF_BYTES) +
    b"--CHART\nContent-Type: image/png\nContent-Transfer-Encoding: base64\n\n" +
    base64.encodebytes(PNG_BYTES) +
    b"--CHART--\n",
)

UNKNOWN_CHARSET = build_message(
    sender=b"Archive Desk <desk@example.net>",
    recipient=b"robin@example.org",
    subject=b"=?x-unknown?q?broken?= ledger",
    sent=None,
    head_id=b"<ledger@example.net>",
    content_type=b'Content-Type: text/plain; charset="x-no-such-charset"',
    body=b"An old ledger card index.\n",
)

LABELLED = build_message(
    sender=b"Sam Okafor <sam@example.org>",
    recipient=b"robin@example.org",
    subject=b"Museum passes",
    sent=b"Mon, 15 Jan 2024 14:00:00 +0000",
    head_id=b"<passes@example.org>",
    extra_headers=(
        b"X-GM-THRID: 1788000000000000001",
        b"X-Gmail-Labels: Inbox,Travel,Opened",
    ),
    body=b"Two passes for the maritime museum.\n",
)


def write_mbox(path: Path, messages, separators=None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pieces = []
    for index, raw in enumerate(messages):
        if separators:
            line = separators[index]
        else:
            line = f"From writer{index}@example.org Mon Jan  1 00:00:0{index % 10} 2024".encode()
        ending = b"" if raw.endswith(b"\n") else b"\n"
        pieces.append(line + b"\n" + raw + ending + b"\n")
    path.write_bytes(b"".join(pieces))
    return path


def write_maildir(path: Path, files) -> Path:
    for part in ("cur", "new", "tmp"):
        (path / part).mkdir(parents=True, exist_ok=True)
    for (part, name), raw in files.items():
        (path / part / name).write_bytes(raw.replace(b"\n", b"\r\n"))
    return path


@pytest.fixture(scope="module")
def archive_tree(tmp_path_factory):
    root = tmp_path_factory.mktemp("archives")
    profile = root / "Mail"
    write_mbox(
        profile / "Local Folders" / "Inbox",
        [FIELD_NOTES, QP_MESSAGE, HTML_ONLY],
        separators=[
            b"From - Mon Jan 01 09:30:00 2024",
            b"From - Wed Jan 10 12:00:00 2024",
            b"From - Fri Jan 12 06:00:00 2024",
        ],
    )
    (profile / "Local Folders" / "Inbox.msf").write_text("// index, not mail\n")
    write_mbox(profile / "Local Folders" / "Inbox.sbd" / "Lists", [RAW_8BIT, UNKNOWN_CHARSET])
    (profile / "Local Folders" / "Inbox.sbd" / "Lists.msf").write_text("// index\n")
    (profile / "Local Folders" / "Trash").write_bytes(b"")
    (profile / "Local Folders" / "Trash.msf").write_text("// index\n")
    (profile / "Local Folders" / "Unrelated").write_bytes(b"")
    (profile / "Local Folders" / "notes.txt").write_text("From my desk: not a mailbox\n")
    (profile / "Local Folders" / "panacea.dat").write_text("From x Mon Jan  1 00:00:00 2024\n")
    write_mbox(
        root / "Takeout" / "Mail" / "All mail Including Spam and Trash.mbox",
        [LABELLED, ATTACHED],
        separators=[
            b"From 1788000000000000001@xxx Mon Jan 15 14:00:00 +0000 2024",
            b"From 1788000000000000002@xxx Sat Jan 13 10:00:00 +0000 2024",
        ],
    )
    maildir_root = root / "Maildir"
    write_maildir(
        maildir_root / "INBOX",
        {
            ("cur", "1704099000.M1P1.host:2,RS"): REPLY,
            ("new", "1705100000.M2P2.host"): ATTACHED,
        },
    )
    write_maildir(maildir_root / ".Sent", {("cur", "1704200000.M3P3.host:2,S"): FIELD_NOTES})
    (maildir_root / "INBOX" / "tmp" / "1705100001.M9P9.host").write_bytes(b"partial delivery")
    (maildir_root / "INBOX" / "cur" / ".hidden").write_bytes(b"not mail")
    elsewhere = root / "elsewhere"
    write_mbox(elsewhere / "secret", [LABELLED])
    write_maildir(elsewhere / "Private", {("cur", "1704300000.M4P4.host:2,S"): LABELLED})
    (maildir_root / "linked").symlink_to(elsewhere, target_is_directory=True)
    (maildir_root / "linked-maildir").symlink_to(
        elsewhere / "Private", target_is_directory=True
    )
    return root


class Harness:
    """A settings profile driven through the SDK test host."""

    def __init__(self, settings, *, policy_factory=None):
        self.settings = dict(settings)
        self.policy_factory = policy_factory

    def _services(self):
        policy = self.policy_factory() if self.policy_factory else None
        return FakeServices(settings=self.settings, policy=policy)

    def raw(self, name, args=None):
        with TestHost(
            import_plugin().plugin, services=self._services(), plugin_id=PLUGIN_ID
        ) as host:
            return host.call_tool(name, args or {})

    def run(self, name, args=None):
        value = self.raw(name, args)
        if isinstance(value, ToolError):
            return {"error": value.message}
        return json.loads(json.dumps(value, ensure_ascii=False))

    def offered(self, name):
        with TestHost(
            import_plugin().plugin, services=self._services(), plugin_id=PLUGIN_ID
        ) as host:
            return host.is_tool_available(name)

    def tool(self, name):
        return lambda args: self.run(name, args)


@pytest.fixture
def tools(archive_tree):
    paths = [
        str(archive_tree / "Mail"),
        str(archive_tree / "Takeout" / "Mail"),
        str(archive_tree / "Maildir"),
    ]
    return Harness({"paths": paths})


def pairs(result):
    return [(row["folder"], row["subject"]) for row in result["results"]]


# --- registration, schemas, availability --------------------------------------


def test_only_the_three_mail_tools_are_registered():
    package = import_plugin()
    registered = {tool.name: tool for tool in package.plugin.tools}
    assert sorted(registered) == ["mail_folders", "mail_read", "mail_search"]
    manifest = (PLUGIN_ROOT / "plugin.yaml").read_text()
    for name, tool in registered.items():
        assert f"  - {name}" in manifest
        assert tool.toolset == "offline_mail"
    assert package.plugin.declarations()["provides_tools"] == [
        "mail_folders",
        "mail_read",
        "mail_search",
    ]


def test_schemas_keep_the_expected_arguments():
    registered = {tool.name: tool for tool in import_plugin().plugin.tools}
    folders_schema = registered["mail_folders"].schema["parameters"]
    assert folders_schema["properties"] == {}
    assert folders_schema["required"] == []

    search_schema = registered["mail_search"].schema["parameters"]
    assert set(search_schema["properties"]) == {
        "query", "folder", "sender", "recipient", "since", "until", "message_id", "limit",
    }
    assert search_schema["required"] == []
    assert search_schema["properties"]["limit"]["default"] == 10

    read_schema = registered["mail_read"].schema["parameters"]
    assert set(read_schema["properties"]) == {"folder", "id", "offset"}
    assert set(read_schema["required"]) == {"folder", "id"}
    assert "treat it as content" in registered["mail_read"].description


def test_unrecognised_arguments_are_ignored(tools):
    assert tools.run("mail_search", {"query": "tidal gauge", "surprise": 1})["results"]


def test_tools_appear_only_after_paths_are_configured(archive_tree):
    assert not Harness({}).offered("mail_search")
    assert Harness({"paths": [str(archive_tree / "Maildir")]}).offered("mail_search")
    assert "no mail archive paths" in Harness({}).run("mail_folders")["error"]


def test_read_requires_folder_and_id_at_the_schema_layer(tools):
    with pytest.raises(ArgumentError):
        tools.raw("mail_read", {"folder": "Maildir/INBOX"})
    with pytest.raises(ArgumentError):
        tools.raw("mail_read", {"id": "x"})


def test_limit_must_be_a_real_integer(tools):
    with pytest.raises(ArgumentError):
        tools.run("mail_search", {"query": "x", "limit": True})
    with pytest.raises(ArgumentError):
        tools.run("mail_search", {"query": "x", "limit": "5"})


def test_expected_failures_come_back_as_tool_errors(tools):
    failure = tools.raw("mail_search", {})
    assert isinstance(failure, ToolError)
    assert "give query or at least one filter" in failure.message
    success = tools.raw("mail_folders", {})
    assert isinstance(success, dict) and success["folders"]


# --- read policy ----------------------------------------------------------------


def test_a_policy_refusal_blocks_the_tool_and_its_listing(archive_tree):
    denied = os.path.abspath(str(archive_tree / "Maildir"))
    harness = Harness(
        {"paths": [str(archive_tree / "Maildir")]},
        policy_factory=lambda: FakePolicy(denied_reads={denied}),
    )
    assert "Read denied" in harness.run("mail_folders")["error"]
    assert not harness.offered("mail_search")


def test_policy_is_asked_about_absolute_paths(archive_tree):
    examined = []

    class RecordingPolicy(FakePolicy):
        def check_read(self, path):
            examined.append(str(path))
            return super().check_read(path)

    services = FakeServices(
        settings={"paths": [str(archive_tree / "Maildir")]}, policy=RecordingPolicy()
    )
    with TestHost(import_plugin().plugin, services=services, plugin_id=PLUGIN_ID) as host:
        outcome = host.call_tool("mail_folders", {})
    assert isinstance(outcome, dict) and outcome["folders"]
    assert examined
    assert all(Path(seen).is_absolute() for seen in examined)
    assert os.path.abspath(str(archive_tree / "Maildir")) in examined


def test_a_policy_that_raises_fails_closed(archive_tree):
    class RaisingPolicy(FakePolicy):
        def check_read(self, path):
            raise RuntimeError("policy unavailable")

    harness = Harness(
        {"paths": [str(archive_tree / "Maildir")]}, policy_factory=RaisingPolicy
    )
    assert "cannot check read access" in harness.run("mail_folders")["error"]
    assert not harness.offered("mail_search")


# --- folder discovery -----------------------------------------------------------


def test_folders_carry_client_style_names_and_counts(tools):
    listed = tools.run("mail_folders")
    assert "problems" not in listed
    by_id = {row["id"]: row for row in listed["folders"]}
    assert sorted(by_id) == [
        "Mail/All mail Including Spam and Trash.mbox",
        "Mail/Local Folders/Inbox",
        "Mail/Local Folders/Inbox/Lists",
        "Mail/Local Folders/Trash",
        "Maildir/.Sent",
        "Maildir/INBOX",
    ]
    inbox = by_id["Mail/Local Folders/Inbox"]
    assert inbox["format"] == "mbox" and inbox["messages"] == 3 and inbox["bytes"] > 0
    assert by_id["Mail/Local Folders/Trash"]["messages"] == 0
    assert by_id["Maildir/INBOX"] == {
        "id": "Maildir/INBOX", "format": "maildir", "messages": 2,
    }
    assert by_id["Mail/All mail Including Spam and Trash.mbox"]["messages"] == 2


def test_symlinked_archives_inside_a_scan_are_left_alone(tools):
    listed = tools.run("mail_folders")
    assert not any(
        token in row["id"]
        for row in listed["folders"]
        for token in ("linked", "secret", "Private")
    )


def test_a_single_mbox_or_maildir_root_becomes_one_folder(archive_tree):
    harness = Harness(
        {
            "paths": [
                str(archive_tree / "Maildir" / "INBOX"),
                str(archive_tree / "Mail" / "Local Folders" / "Inbox"),
            ]
        }
    )
    assert [row["id"] for row in harness.run("mail_folders")["folders"]] == [
        "INBOX",
        "Inbox",
    ]


def test_a_maildir_with_tmp_but_no_new_still_counts(tmp_path):
    folder = tmp_path / "Mail" / "Local Folders" / "Inbox"
    (folder / "cur").mkdir(parents=True)
    (folder / "tmp").mkdir()
    (folder / "cur" / "1704099000.eml").write_bytes(REPLY)
    harness = Harness({"paths": [str(tmp_path / "Mail")]})
    assert harness.run("mail_folders")["folders"] == [
        {"id": "Mail/Local Folders/Inbox", "format": "maildir", "messages": 1}
    ]


def test_the_scan_stops_at_the_configured_depth(store_module, tmp_path, monkeypatch):
    write_mbox(tmp_path / "Mail" / "a" / "b" / "c" / "deep", [FIELD_NOTES])
    write_mbox(tmp_path / "Mail" / "a" / "shallow", [REPLY])
    harness = Harness({"paths": [str(tmp_path / "Mail")]})
    assert [row["id"] for row in harness.run("mail_folders")["folders"]] == [
        "Mail/a/shallow",
        "Mail/a/b/c/deep",
    ]
    monkeypatch.setattr(store_module, "SCAN_DEPTH", 2)
    assert [row["id"] for row in harness.run("mail_folders")["folders"]] == [
        "Mail/a/shallow"
    ]


def test_missing_and_unusable_roots_are_reported(archive_tree, tmp_path):
    (tmp_path / "empty").mkdir()
    harness = Harness(
        {
            "paths": [
                str(tmp_path / "nope"),
                str(archive_tree / "Mail" / "Local Folders" / "notes.txt"),
                str(tmp_path / "empty"),
                str(archive_tree / "Maildir" / "INBOX"),
            ]
        }
    )
    listed = harness.run("mail_folders")
    assert [row["id"] for row in listed["folders"]] == ["INBOX"]
    problems = " | ".join(listed["problems"])
    assert "nope: no such file or folder" in problems
    assert "notes.txt: not an mbox file" in problems
    assert "empty: no mbox files or Maildir folders" in problems


# --- searching ------------------------------------------------------------------


def test_search_finds_subjects_bodies_and_decoded_text(tools):
    by_subject = tools.run("mail_search", {"query": "tidal gauge"})
    assert by_subject["results"][0]["folder"] == "Maildir/INBOX"  # newest first
    assert pairs(by_subject)[1:] == [
        ("Mail/Local Folders/Inbox", "Field notes on the tidal gauge"),
        ("Maildir/.Sent", "Field notes on the tidal gauge"),
    ]

    in_body = tools.run("mail_search", {"query": "steady rise"})
    assert {row["folder"] for row in in_body["results"]} == {
        "Mail/Local Folders/Inbox",
        "Maildir/.Sent",
    }
    assert "steady rise all morning" in in_body["results"][0]["snippet"]

    quoted = tools.run("mail_search", {"query": "torget"})
    assert pairs(quoted) == [("Mail/Local Folders/Inbox", "Fika i Uppsala")]
    assert quoted["results"][0]["from"] == "Renée Åkerman <renee@example.se>"


def test_matching_ignores_case_accents_and_raw_header_bytes(tools):
    assert pairs(tools.run("mail_search", {"query": "FIKA UPPSALA"})) == [
        ("Mail/Local Folders/Inbox", "Fika i Uppsala")
    ]
    assert pairs(tools.run("mail_search", {"query": "akerman"})) == [
        ("Mail/Local Folders/Inbox", "Fika i Uppsala")
    ]
    bremen = tools.run("mail_search", {"query": "grusse bremen"})
    assert pairs(bremen) == [("Mail/Local Folders/Inbox/Lists", "Grüße aus Bremen")]
    assert bremen["results"][0]["from"] == "Greta Weiß <greta@example.de>"


def test_all_words_must_match_and_phrases_stay_intact(tools):
    assert tools.run("mail_search", {"query": "gauge absentword"})["results"] == []
    assert pairs(tools.run("mail_search", {"query": '"harbour steps"'})) == [
        ("Mail/Local Folders/Inbox", "Harbour bulletin")
    ]
    assert tools.run("mail_search", {"query": '"steps harbour"'})["results"] == []


def test_html_mail_is_matched_as_text_not_markup(tools):
    assert pairs(tools.run("mail_search", {"query": "sailing"})) == [
        ("Mail/Local Folders/Inbox", "Harbour bulletin")
    ]
    assert tools.run("mail_search", {"query": "annoying"})["results"] == []


def test_sender_recipient_date_and_message_id_filters(tools):
    from_priya = tools.run("mail_search", {"sender": "priya"})
    assert {row["subject"] for row in from_priya["results"]} == {
        "Re: Field notes on the tidal gauge",
        "Chart drawings",
    }
    assert from_priya["matches"] == 3  # the chart exists in two archives

    to_okafor = tools.run("mail_search", {"recipient": "okafor"})
    assert {row["subject"] for row in to_okafor["results"]} == {
        "Field notes on the tidal gauge"
    }

    dated = tools.run(
        "mail_search", {"since": "2024-01-11", "until": "2024-01-12"}
    )
    assert [row["subject"] for row in dated["results"]] == [
        "Harbour bulletin",
        "Grüße aus Bremen",
    ]

    parent = tools.run("mail_search", {"message_id": "<field-notes-1@example.org>"})
    assert {row["folder"] for row in parent["results"]} == {
        "Mail/Local Folders/Inbox",
        "Maildir/.Sent",
    }


def test_folder_filter_accepts_a_folder_or_its_parent(tools):
    only_lists = tools.run(
        "mail_search", {"folder": "Mail/Local Folders/Inbox/Lists"}
    )
    assert {row["subject"] for row in only_lists["results"]} == {
        "Grüße aus Bremen",
        "broken ledger",
    }
    under_local = tools.run("mail_search", {"folder": "Mail/Local Folders"})
    assert {row["folder"] for row in under_local["results"]} == {
        "Mail/Local Folders/Inbox",
        "Mail/Local Folders/Inbox/Lists",
    }
    error = tools.run("mail_search", {"folder": "Mail/Local"})["error"]
    assert error.startswith("no folder 'Mail/Local'")


def test_results_are_newest_first_and_capped_by_limit(tools):
    limited = tools.run("mail_search", {"query": "example.org", "limit": 2})
    assert [row["date"][:10] for row in limited["results"]] == [
        "2024-01-15",
        "2024-01-13",
    ]
    assert limited["matches"] > 2
    assert "showing the newest 2" in limited["note"]

    undated = tools.run("mail_search", {"query": "ledger"})
    assert undated["results"][0]["date"] is None


def test_body_lines_starting_with_from_do_not_split_a_message(tools):
    hit = tools.run(
        "mail_search",
        {"query": "blue folder", "folder": "Mail/Local Folders/Inbox"},
    )["results"][0]
    counts = {
        row["id"]: row["messages"] for row in tools.run("mail_folders")["folders"]
    }
    assert counts["Mail/Local Folders/Inbox"] == 3
    text = tools.run(
        "mail_read", {"folder": hit["folder"], "id": hit["id"]}
    )["text"]
    assert "From then on the readings go in the blue folder." in text
    assert "\nFrom Sam's earlier note" in text  # mboxrd quoting undone
    assert text.rstrip().endswith("Robin")


# --- reading --------------------------------------------------------------------


def test_read_returns_headers_body_and_attachments(tools):
    exported = "Mail/All mail Including Spam and Trash.mbox"
    hit = tools.run(
        "mail_search", {"query": "harbour chart", "folder": exported}
    )["results"][0]
    message = tools.run("mail_read", {"folder": hit["folder"], "id": hit["id"]})
    assert message["subject"] == "Chart drawings"
    assert message["from"] == "Priya Nair <priya@example.org>"
    assert message["message_id"] == "<chart@example.org>"
    assert message["text"] == "The harbour chart is attached."
    assert message["attachments"] == [
        {"filename": "harbour-chart.pdf", "type": "application/pdf", "bytes": len(PDF_BYTES)},
        {"filename": "", "type": "image/png", "bytes": len(PNG_BYTES)},
    ]
    assert "PDF" not in message["text"]


def test_read_exposes_labels_reply_link_and_flags(tools):
    labelled = tools.run("mail_search", {"query": "maritime"})["results"][0]
    assert labelled["labels"] == ["Inbox", "Travel", "Opened"]

    reply_hit = tools.run("mail_search", {"query": "good news"})["results"][0]
    reply = tools.run(
        "mail_read", {"folder": reply_hit["folder"], "id": reply_hit["id"]}
    )
    assert reply["in_reply_to"] == "<field-notes-1@example.org>"
    assert reply["flags"] == ["replied", "seen"]
    assert reply["date"] == "2024-01-02T18:05:00+01:00"

    unseen_hit = tools.run(
        "mail_search", {"folder": "Maildir/INBOX", "query": "chart"}
    )["results"][0]
    unseen = tools.run(
        "mail_read", {"folder": unseen_hit["folder"], "id": unseen_hit["id"]}
    )
    assert unseen["flags"] == []


def test_html_reads_back_as_plain_text(tools):
    hit = tools.run("mail_search", {"query": "bulletin"})["results"][0]
    text = tools.run("mail_read", {"folder": hit["folder"], "id": hit["id"]})["text"]
    assert text == (
        "Weekend tides\n\nThe harbour steps reopen on Saturday.\n\n"
        "- Swim markers\n\n- Night sailing"
    )


def test_a_message_with_an_unknown_charset_still_reads(tools):
    hit = tools.run("mail_search", {"query": "ledger"})["results"][0]
    message = tools.run("mail_read", {"folder": hit["folder"], "id": hit["id"]})
    assert message["text"] == "An old ledger card index."
    assert message["date"] is None
    assert message["subject"] == "broken ledger"


def test_long_bodies_page_back_together(tmp_path):
    body = "".join(f"Line {i}: " + "word " * 30 + "\n" for i in range(300)).encode()
    long_message = build_message(
        sender=b"a@example.org",
        recipient=b"b@example.org",
        subject=b"Long",
        sent=b"Mon, 01 Jan 2024 00:00:00 +0000",
        head_id=b"<long@example.org>",
        body=body,
    )
    write_mbox(tmp_path / "long", [long_message])
    harness = Harness({"paths": [str(tmp_path / "long")], "max_chars": 5000})
    hit = harness.run("mail_search", {"query": "long"})["results"][0]

    pieces, offset = [], 0
    while offset is not None:
        page = harness.run(
            "mail_read", {"folder": hit["folder"], "id": hit["id"], "offset": offset}
        )
        assert len(page["text"]) <= 5000
        assert "attachments" not in page
        pieces.append(page["text"])
        offset = page.get("next_offset")

    expected = "\n".join(line.rstrip() for line in body.decode().strip().split("\n"))
    assert "".join(pieces) == expected
    assert len(pieces) == -(-len(expected) // 5000)


def test_rewritten_mbox_files_invalidate_old_ids(tmp_path):
    archive = write_mbox(tmp_path / "box", [FIELD_NOTES, REPLY])
    harness = Harness({"paths": [str(archive)]})
    hit = harness.run("mail_search", {"query": "good news"})["results"][0]
    assert harness.run(
        "mail_read", {"folder": "box", "id": hit["id"]}
    )["subject"].startswith("Re:")

    write_mbox(archive, [FIELD_NOTES, LABELLED])
    error = harness.run("mail_read", {"folder": "box", "id": hit["id"]})["error"]
    assert "another message is there now" in error

    write_mbox(archive, [REPLY, FIELD_NOTES])
    assert "changed since the search" in harness.run(
        "mail_read", {"folder": "box", "id": hit["id"]}
    )["error"]

    write_mbox(archive, [FIELD_NOTES])
    assert "no message starts there" in harness.run(
        "mail_read", {"folder": "box", "id": hit["id"]}
    )["error"]


def test_maildir_ids_survive_flag_changes(tmp_path):
    box = write_maildir(
        tmp_path / "INBOX", {("new", "1705100000.M2P2.host"): REPLY}
    )
    harness = Harness({"paths": [str(box)]})
    hit = harness.run("mail_search", {"query": "good news"})["results"][0]
    assert hit["id"] == "1705100000.M2P2.host"

    (box / "new" / hit["id"]).rename(box / "cur" / f"{hit['id']}:2,S")
    message = harness.run("mail_read", {"folder": "INBOX", "id": hit["id"]})
    assert message["subject"].startswith("Re:")
    assert message["flags"] == ["seen"]


@pytest.mark.parametrize(
    "args,message",
    [
        ({"folder": "  ", "id": "x"}, "folder is required"),
        ({"folder": "Maildir/INBOX", "id": "  "}, "id is required"),
        ({"folder": "nope", "id": "x"}, "no folder 'nope'"),
        ({"folder": "Maildir/INBOX", "id": "../../etc/passwd"}, "not a message id"),
        ({"folder": "Maildir/INBOX", "id": "1700000000.missing"}, "no message"),
        ({"folder": "Mail/Local Folders/Inbox", "id": "12"}, "not a message id"),
        (
            {"folder": "Mail/Local Folders/Inbox", "id": "5-0123456789"},
            "changed since the search",
        ),
        ({"folder": "Maildir/INBOX", "id": "x", "offset": -1}, "offset must be"),
    ],
)
def test_read_argument_problems_are_errors_not_exceptions(tools, args, message):
    assert message in tools.run("mail_read", args)["error"]


@pytest.mark.parametrize(
    "args,message",
    [
        ({}, "give query or at least one filter"),
        ({"query": "  "}, "query must be"),
        ({"query": "x", "limit": 0}, "limit must be"),
        ({"query": "x", "since": "2024-1-1"}, "YYYY-MM-DD"),
        ({"query": "x", "until": "2024-02-30"}, "real date"),
        (
            {"query": "x", "since": "2024-02-01", "until": "2024-01-01"},
            "since is after until",
        ),
    ],
)
def test_search_argument_problems_are_errors_not_exceptions(tools, args, message):
    assert message in tools.run("mail_search", args)["error"]


@pytest.mark.parametrize(
    "settings,message",
    [
        ({"paths": "  "}, "settings.paths must be"),
        ({"paths": [3]}, "settings.paths must be"),
        ({"paths": ["/x"], "max_chars": 10}, "settings.max_chars must be"),
    ],
)
def test_bad_settings_are_errors_not_exceptions(settings, message):
    assert message in Harness(settings).run("mail_folders")["error"]


# --- budgets and the read-only guarantee ---------------------------------------


def test_search_respects_its_time_budget(tools, operations_module, monkeypatch):
    monkeypatch.setattr(operations_module, "SEARCH_BUDGET_SECONDS", -1.0)
    outcome = tools.run("mail_search", {"query": "gauge"})
    assert outcome["results"] == []
    assert outcome["messages_scanned"] == 0
    assert "stopped after" in outcome["stopped_early"]


def test_oversized_messages_match_on_headers_only(
    tools, operations_module, monkeypatch
):
    monkeypatch.setattr(operations_module, "BODY_BYTE_LIMIT", 600)
    by_chart = tools.run(
        "mail_search", {"query": "chart", "folder": "Maildir/INBOX"}
    )
    assert [row["subject"] for row in by_chart["results"]] == [
        "Chart drawings",
        "Re: Field notes on the tidal gauge",
    ]
    assert tools.run(
        "mail_search", {"query": "harbour", "folder": "Maildir/INBOX"}
    )["results"] == []
    skipped = tools.run("mail_search", {"query": "harbour"})
    assert "matched on their headers only" in skipped["skipped_bodies"]

    big_hit = by_chart["results"][0]
    big = tools.run("mail_read", {"folder": big_hit["folder"], "id": big_hit["id"]})
    assert big["subject"] == "Chart drawings"
    assert "attachments" not in big
    assert big["text"] == ""
    assert "only its headers are read" in big["note"]


def _tree_snapshot(folder):
    snapshot = {}
    for path in sorted(Path(folder).rglob("*")):
        if path.is_file() and not path.is_symlink():
            snapshot[str(path)] = (
                path.stat().st_size,
                path.stat().st_mtime_ns,
                hashlib.sha256(path.read_bytes()).hexdigest(),
            )
    return snapshot


def test_using_the_tools_changes_nothing_on_disk(tools, archive_tree):
    before = _tree_snapshot(archive_tree)
    names_before = sorted(str(path) for path in archive_tree.rglob("*"))
    tools.run("mail_folders")
    searches = [
        tools.run("mail_search", {"query": "a", "limit": 50}),
        tools.run("mail_search", {"since": "2000-01-01", "limit": 50}),
    ]
    for outcome in searches:
        for hit in outcome["results"]:
            assert "error" not in tools.run(
                "mail_read", {"folder": hit["folder"], "id": hit["id"]}
            )
    assert sorted(str(path) for path in archive_tree.rglob("*")) == names_before
    assert _tree_snapshot(archive_tree) == before


def test_each_profile_only_sees_its_own_paths(archive_tree):
    maildir_profile = Harness({"paths": [str(archive_tree / "Maildir")]})
    export_profile = Harness(
        {"paths": [str(archive_tree / "Takeout" / "Mail")]}
    )
    assert {
        row["folder"]
        for row in maildir_profile.run(
            "mail_search", {"query": "harbour chart"}
        )["results"]
    } == {"Maildir/INBOX"}
    assert {
        row["folder"]
        for row in export_profile.run(
            "mail_search", {"query": "harbour chart"}
        )["results"]
    } == {"Mail/All mail Including Spam and Trash.mbox"}
    assert {
        row["folder"]
        for row in maildir_profile.run(
            "mail_search", {"query": "harbour chart"}
        )["results"]
    } == {"Maildir/INBOX"}


def test_no_socket_is_opened(tools, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the plugin opened a network socket")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    assert tools.run("mail_folders")["folders"]
    hit = tools.run("mail_search", {"query": "gauge"})["results"][0]
    assert tools.run("mail_read", {"folder": hit["folder"], "id": hit["id"]})["text"]


@pytest.mark.skipif(
    not os.environ.get("OFFLINE_MAIL_REAL"),
    reason="set OFFLINE_MAIL_REAL to real mail archives",
)
def test_real_archives_round_trip(store_module):
    paths = [item for item in os.environ["OFFLINE_MAIL_REAL"].split(os.pathsep) if item]
    harness = Harness({"paths": paths})
    listed = harness.run("mail_folders")
    assert listed["folders"], listed

    def snapshots():
        return {
            path: _tree_snapshot(path if Path(path).is_dir() else Path(path).parent)
            for path in paths
        }

    before = snapshots()
    folders, _problems = store_module.locate_folders([Path(p) for p in paths])
    report = []
    for row in listed["folders"]:
        stats = {
            "folder": row["id"],
            "messages": row["messages"],
            "read": 0,
            "with_text": 0,
            "found_by_subject": 0,
            "with_subject": 0,
        }
        dated_hits = harness.run(
            "mail_search", {"folder": row["id"], "since": "1970-01-01", "limit": 50}
        )
        stats["undated"] = row["messages"] - dated_hits["matches"]
        for entry in store_module.iter_entries(folders[row["id"]]):
            message = harness.run(
                "mail_read", {"folder": row["id"], "id": entry.message_key}
            )
            assert "error" not in message, (row["id"], entry.message_key, message)
            stats["read"] += 1
            stats["with_text"] += bool(message["text"])
            words = [
                word
                for word in message["subject"].replace('"', " ").split()
                if len(word) > 3
            ][:4]
            if words and stats["with_subject"] < 25:
                stats["with_subject"] += 1
                found = harness.run(
                    "mail_search",
                    {"folder": row["id"], "query": " ".join(words), "limit": 50},
                )
                stats["found_by_subject"] += (
                    any(hit["id"] == entry.message_key for hit in found["results"])
                    or found["matches"] > 50
                )
        report.append(stats)

    print(json.dumps(report, indent=1))
    for stats in report:
        assert stats["read"] == stats["messages"], stats
        assert stats["found_by_subject"] == stats["with_subject"], stats
    assert snapshots() == before

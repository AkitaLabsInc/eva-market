"""Folder listings, searches and single-message reads over located archives.

All three operations work from a folder map produced by
:mod:`.archive_store`.  Search parses only the header block for most
messages (falling back to a full parse when a query term is not already in
the headers), keeps just the newest ``limit`` matches, and gives up after a
time budget rather than running forever on a very large archive.
"""
from __future__ import annotations

import email.policy
import heapq
import time
from email.parser import BytesHeaderParser, BytesParser
from typing import Any

from .archive_store import (
    ArchiveLookupError,
    MailFolder,
    count_entries,
    fetch_entry,
    folded_text,
    header_block,
    iter_entries,
)
from .message_text import (
    address_header,
    extract_body,
    flag_words,
    gmail_labels,
    header_text,
    list_attachments,
    make_snippet,
    message_date,
    parse_day,
    query_terms,
)

# Messages larger than this are matched on their headers only.
BODY_BYTE_LIMIT = 25 * 1024 * 1024
# A single search stops after this many seconds and reports where it got to.
SEARCH_BUDGET_SECONDS = 60.0

_HEADER_POLICY = email.policy.compat32
_FULL_POLICY = email.policy.default


def _headers_of(raw: bytes):
    parser = BytesHeaderParser(policy=_HEADER_POLICY)
    return parser.parsebytes(header_block(raw) + b"\n\n")


def _full_message(raw: bytes):
    return BytesParser(policy=_FULL_POLICY).parsebytes(raw)


def _megabyte_label(size: int) -> int:
    return size // (1024 * 1024)


# --- folder listing -----------------------------------------------------------


def describe_folders(folders: dict[str, MailFolder], problems: list[str]) -> dict:
    rows: list[dict[str, Any]] = []
    for folder in folders.values():
        row: dict[str, Any] = {"id": folder.folder_id, "format": folder.folder_format}
        try:
            row["messages"] = count_entries(folder)
            if folder.folder_format == "mbox":
                row["bytes"] = folder.root_path.stat().st_size
        except OSError as exc:
            row["error"] = f"cannot be read: {exc.strerror or exc}"
        rows.append(row)
    result: dict[str, Any] = {"folders": rows}
    if problems:
        result["problems"] = problems
    if not rows:
        result["hint"] = (
            "configure plugins.entries.offline-mail.settings.paths "
            "with mbox files or Maildir folders"
        )
    return result


def choose_folders(
    folders: dict[str, MailFolder], requested: str | None
) -> list[MailFolder]:
    """One folder by id, or every folder nested below that id."""
    if requested is None:
        return list(folders.values())
    if requested in folders:
        return [folders[requested]]
    prefix = requested.rstrip("/") + "/"
    selected = [folder for folder_id, folder in folders.items() if folder_id.startswith(prefix)]
    if not selected:
        raise ArchiveLookupError(
            f"no folder {requested!r}; mail_folders lists the folder ids"
        )
    return selected


# --- search -------------------------------------------------------------------


def run_search(
    folders: dict[str, MailFolder],
    problems: list[str],
    *,
    query: str | None,
    folder: str | None,
    sender: str | None,
    recipient: str | None,
    message_id: str | None,
    since: str | None,
    until: str | None,
    limit: int,
) -> dict:
    selected = choose_folders(folders, folder)
    terms = query_terms(query) if query else []
    sender_folded = folded_text(sender) if sender else None
    recipient_folded = folded_text(recipient) if recipient else None
    wanted_message_id = (
        message_id.strip().strip("<>").casefold() if message_id else None
    )
    since_day = parse_day(since, "since")
    until_day = parse_day(until, "until")
    if since_day and until_day and since_day > until_day:
        raise ArchiveLookupError("since is after until")

    # Min-heap of (timestamp, negative sequence, row): the weakest kept
    # match sits at the front, and equal timestamps favour whichever folder
    # came first in the configured paths.
    newest: list[tuple[float, int, int, dict]] = []
    scanned = 0
    matched = 0
    oversized_headers_only = 0
    unreadable: list[str] = []
    sequence = 0
    deadline = time.monotonic() + SEARCH_BUDGET_SECONDS
    stopped_in: str | None = None

    for current in selected:
        if stopped_in is not None:
            break
        try:
            for entry in iter_entries(current):
                if time.monotonic() > deadline:
                    stopped_in = current.folder_id
                    break
                scanned += 1
                heads = _headers_of(entry.raw_bytes)
                when = message_date(heads)
                if since_day and (when is None or when.date() < since_day):
                    continue
                if until_day and (when is None or when.date() > until_day):
                    continue
                if wanted_message_id is not None and (
                    header_text(heads, "Message-ID").strip("<>").casefold()
                    != wanted_message_id
                ):
                    continue
                from_text = address_header(heads, "From")
                if sender_folded and sender_folded not in folded_text(from_text):
                    continue
                to_text = address_header(heads, "To")
                cc_text = address_header(heads, "Cc")
                if recipient_folded and recipient_folded not in folded_text(
                    f"{to_text} {cc_text}"
                ):
                    continue

                subject = header_text(heads, "Subject")
                body = ""
                if terms:
                    header_search_text = folded_text(
                        f"{subject} {from_text} {to_text} {cc_text}"
                    )
                    still_missing = [
                        term for term in terms if term not in header_search_text
                    ]
                    if still_missing:
                        if len(entry.raw_bytes) > BODY_BYTE_LIMIT:
                            oversized_headers_only += 1
                            continue
                        body = extract_body(_full_message(entry.raw_bytes))[0]
                        folded_body = folded_text(body)
                        if any(term not in folded_body for term in still_missing):
                            continue

                matched += 1
                row: dict[str, Any] = {
                    "folder": current.folder_id,
                    "id": entry.message_key,
                    "date": when.isoformat() if when else None,
                    "from": from_text,
                    "to": to_text,
                    "subject": subject,
                }
                labels = gmail_labels(heads)
                if labels:
                    row["labels"] = labels
                if terms and body:
                    row["snippet"] = make_snippet(body, terms)

                sequence += 1
                stamp = when.timestamp() if when else float("-inf")
                candidate = (stamp, -sequence, sequence, row)
                if len(newest) < limit:
                    heapq.heappush(newest, candidate)
                elif candidate[:2] > newest[0][:2]:
                    heapq.heapreplace(newest, candidate)
        except OSError as exc:
            unreadable.append(
                f"{current.folder_id}: cannot be read: {exc.strerror or exc}"
            )

    ranked = [
        row
        for _stamp, _neg_seq, _seq, row in sorted(
            newest, key=lambda item: item[:2], reverse=True
        )
    ]
    outcome: dict[str, Any] = {
        "results": ranked,
        "matches": matched,
        "messages_scanned": scanned,
    }
    if stopped_in is not None:
        outcome["stopped_early"] = (
            f"stopped after {int(SEARCH_BUDGET_SECONDS)} seconds in folder "
            f"{stopped_in!r}; these are the matches in the messages read so far. "
            "Narrow the search with folder, since/until or sender to cover the rest"
        )
    if matched > len(ranked):
        outcome["note"] = (
            f"showing the newest {len(ranked)} of {matched} matches; "
            "narrow the search or raise limit"
        )
    if oversized_headers_only:
        outcome["skipped_bodies"] = (
            f"{oversized_headers_only} messages over "
            f"{_megabyte_label(BODY_BYTE_LIMIT)} MB were matched on their headers only"
        )
    if unreadable or problems:
        outcome["problems"] = [*problems, *unreadable]
    return outcome


# --- single message -----------------------------------------------------------


def read_one(
    folders: dict[str, MailFolder],
    folder_id: str,
    message_key: str,
    offset: int | None,
    char_limit: int,
) -> dict:
    if folder_id not in folders:
        raise ArchiveLookupError(
            f"no folder {folder_id!r}; mail_folders lists the folder ids"
        )
    folder = folders[folder_id]
    try:
        entry = fetch_entry(folder, message_key)
    except OSError as exc:
        raise ArchiveLookupError(
            f"{folder_id}: cannot be read: {exc.strerror or exc}"
        ) from None

    oversized = len(entry.raw_bytes) > BODY_BYTE_LIMIT
    heads = _headers_of(entry.raw_bytes)
    if oversized:
        text, body_part, full = "", None, None
    else:
        full = _full_message(entry.raw_bytes)
        text, body_part = extract_body(full)

    start = offset or 0
    if start > len(text):
        raise ArchiveLookupError(
            f"offset {start} is past the end of the text ({len(text)} characters)"
        )
    when = message_date(heads)
    result: dict[str, Any] = {
        "folder": folder.folder_id,
        "id": message_key,
        "date": when.isoformat() if when else None,
        "from": address_header(heads, "From"),
        "to": address_header(heads, "To"),
        "cc": address_header(heads, "Cc"),
        "subject": header_text(heads, "Subject"),
        "message_id": header_text(heads, "Message-ID"),
        "in_reply_to": header_text(heads, "In-Reply-To"),
        "text": text[start : start + char_limit],
        "chars": len(text),
        "offset": start,
    }
    if not result["cc"]:
        del result["cc"]
    if not result["in_reply_to"]:
        del result["in_reply_to"]
    labels = gmail_labels(heads)
    if labels:
        result["labels"] = labels
    names_for_flags = flag_words(entry.maildir_flags)
    if names_for_flags is not None:
        result["flags"] = names_for_flags
    if start + char_limit < len(text):
        result["next_offset"] = start + char_limit
    if oversized:
        result["note"] = (
            f"message is over {_megabyte_label(BODY_BYTE_LIMIT)} MB; "
            "only its headers are read"
        )
    elif not text and body_part is None:
        result["note"] = "this message has no plain-text or HTML part"
    if start == 0 and not oversized and full is not None:
        attachments = list_attachments(full, body_part)
        if attachments:
            result["attachments"] = attachments
    return result

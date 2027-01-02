"""Finding mail folders on disk and pulling individual messages out of them.

Two on-disk layouts are supported.  An *mbox* archive keeps many messages
back-to-back in one file, each introduced by a ``From `` separator line.  A
*Maildir* keeps one file per message inside ``cur`` and ``new`` subfolders.
This module only deals with locations and raw bytes: it never writes to the
archive, follows a symlink found during a scan, or opens a network socket.
Interpreting headers and bodies lives in :mod:`.message_text`.
"""
from __future__ import annotations

import hashlib
import os
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

# How far below a configured folder the scan may look for further folders.
SCAN_DEPTH = 8
# Refuse to offer an unbounded number of folders to the model.
FOLDER_LIMIT = 1000
# Message text returned by one read is capped by the caller; see __init__.
DEFAULT_READ_CHARS = 12000
READ_CHARS_FLOOR = 1000
READ_CHARS_CEILING = 100000

# File-name endings that belong to supporting mail files, never message data.
IGNORED_SUFFIXES = frozenset(
    {".msf", ".dat", ".json", ".sqlite", ".db", ".html", ".js", ".lock", ".tmp"}
)
# Subfolders of a Maildir that hold deliveries in progress or finished mail;
# a scan records the Maildir itself and does not descend into these.
MAILDIR_WORK_DIRS = frozenset({"cur", "new", "tmp"})

# A genuine separator carries a clock time and a four-digit year after the
# sending address, e.g. ``From ada@example.org Mon Jan  1 09:30:00 2024``.
# Requiring both stops a body sentence beginning "From then on ..." from
# looking like the start of a new message.
SEPARATOR_RE = re.compile(rb"^From \S+.*\d:\d\d.*\d{4}")
MESSAGE_KEY_RE = re.compile(r"(\d+)-([0-9a-f]{10})")


class ArchiveSettingsError(ValueError):
    """The configured archive paths or read size cannot be used as given."""


class ArchiveLookupError(ValueError):
    """The requested folder or message is not there (any more)."""


@dataclass(frozen=True)
class MailFolder:
    """One mbox file or Maildir reachable from the plugin settings."""

    folder_id: str
    root_path: Path
    folder_format: str  # "mbox" or "maildir"


@dataclass(frozen=True)
class RawMessage:
    """A message exactly as stored, plus the key mail_search handed out."""

    message_key: str
    raw_bytes: bytes
    maildir_flags: str | None


# --- settings ---------------------------------------------------------------


def roots_from_setting(value) -> list[Path]:
    """Turn ``settings.paths`` into paths, accepting one bare string too."""
    if value is None or value == "":
        return []
    candidates = [value] if isinstance(value, str) else value
    if not isinstance(candidates, list) or any(
        not isinstance(item, str) or not item.strip() for item in candidates
    ):
        raise ArchiveSettingsError(
            "settings.paths must be a list of mbox files, Maildir folders or folders holding them"
        )
    return [Path(item.strip()).expanduser() for item in candidates]


def character_limit(value) -> int:
    """Validate ``settings.max_chars``; unset means the default page size."""
    if value is None or value == "":
        return DEFAULT_READ_CHARS
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not READ_CHARS_FLOOR <= value <= READ_CHARS_CEILING
    ):
        raise ArchiveSettingsError(
            f"settings.max_chars must be an integer from {READ_CHARS_FLOOR} to {READ_CHARS_CEILING}"
        )
    return value


# --- recognising folders ----------------------------------------------------


def is_separator_line(line: bytes) -> bool:
    return line.startswith(b"From ") and SEPARATOR_RE.match(line) is not None


def looks_like_maildir(path: Path) -> bool:
    return (path / "cur").is_dir() and ((path / "new").is_dir() or (path / "tmp").is_dir())


def looks_like_mbox(path: Path) -> bool:
    if path.name.startswith(".") or path.suffix.lower() in IGNORED_SUFFIXES:
        return False
    try:
        if not path.is_file():
            return False
        if path.stat().st_size == 0:
            # Some mail programs represent an empty folder as a zero-length
            # data file sitting beside its index file.
            return (path.parent / (path.name + ".msf")).is_file()
        with path.open("rb") as stream:
            return is_separator_line(stream.readline(4096))
    except OSError:
        return False


def _display_id(parts: tuple[str, ...]) -> str:
    """Render path parts the way a mail client names nested folders."""
    rendered = []
    for part in parts:
        rendered.append(part[: -len(".sbd")] if part.endswith(".sbd") else part)
    return "/".join(rendered)


def locate_folders(roots: list[Path]) -> tuple[dict[str, MailFolder], list[str]]:
    """Map every folder id under *roots* to its folder, collecting problems.

    A root that is itself a Maildir or an mbox file becomes exactly one
    folder named after it.  Any other directory is walked (without following
    symlinks) and each archive found inside is named root-name plus the
    relative path, so a Thunderbird ``Inbox.sbd/Lists`` file appears as
    ``<root>/Inbox/Lists``.
    """
    folders: dict[str, MailFolder] = {}
    problems: list[str] = []

    def register(folder_id: str, location: Path, folder_format: str) -> None:
        if len(folders) >= FOLDER_LIMIT:
            return
        unique_id = folder_id
        suffix = 2
        while unique_id in folders:
            unique_id = f"{folder_id} ({suffix})"
            suffix += 1
        folders[unique_id] = MailFolder(unique_id, location, folder_format)

    for root in roots:
        if looks_like_maildir(root):
            register(root.name or str(root), root, "maildir")
            continue
        if root.is_file():
            if looks_like_mbox(root):
                register(root.name, root, "mbox")
            else:
                problems.append(
                    f"{root}: not an mbox file (it does not start with a 'From ' line)"
                )
            continue
        if not root.is_dir():
            problems.append(f"{root}: no such file or folder")
            continue

        found_before = len(folders)
        label = root.name or str(root)
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            current = Path(dirpath)
            relative = current.relative_to(root).parts
            # At the depth limit we still list files in this directory, but
            # no subfolder is examined or entered.
            candidates = [] if len(relative) >= SCAN_DEPTH else sorted(dirnames)
            descend: list[str] = []
            for dirname in candidates:
                child = current / dirname
                if child.is_symlink():
                    continue
                if looks_like_maildir(child):
                    register(
                        _display_id((label, *relative, dirname)), child, "maildir"
                    )
                if dirname not in MAILDIR_WORK_DIRS:
                    descend.append(dirname)
            dirnames[:] = descend
            for filename in sorted(filenames):
                candidate = current / filename
                if candidate.is_symlink():
                    continue
                if looks_like_mbox(candidate):
                    register(
                        _display_id((label, *relative, filename)), candidate, "mbox"
                    )
        if len(folders) == found_before:
            problems.append(f"{root}: no mbox files or Maildir folders in this folder")

    if len(folders) >= FOLDER_LIMIT:
        problems.append(f"only the first {FOLDER_LIMIT} folders are offered")
    return folders, problems


# --- raw message streams ----------------------------------------------------


def header_block(raw: bytes) -> bytes:
    """Everything before the first blank line separating headers and body."""
    stops = []
    for ending in (b"\r\n\r\n", b"\n\r\n", b"\n\n"):
        at = raw.find(ending)
        if at != -1:
            stops.append(at)
    return raw[: min(stops)] if stops else raw


def _fingerprint(block: bytes) -> str:
    return hashlib.sha256(block).hexdigest()[:10]


def _restore_from_line(line: bytes) -> bytes:
    """Undo mboxrd quoting: a quoted body line lost exactly one ``>``."""
    markers = 0
    while markers < len(line) and line[markers : markers + 1] == b">":
        markers += 1
    if markers and line[markers:].startswith(b"From "):
        return line[1:]
    return line


def _iter_mbox_entries(folder: MailFolder) -> Iterator[RawMessage]:
    position = 0
    start: int | None = None
    chunks: list[bytes] = []
    with folder.root_path.open("rb") as stream:
        for line in stream:
            if is_separator_line(line):
                if start is not None:
                    blob = b"".join(chunks)
                    yield RawMessage(
                        f"{start}-{_fingerprint(header_block(blob))}", blob, None
                    )
                start, chunks = position, []
            elif start is not None:
                chunks.append(_restore_from_line(line))
            position += len(line)
    if start is not None:
        blob = b"".join(chunks)
        yield RawMessage(f"{start}-{_fingerprint(header_block(blob))}", blob, None)


def _maildir_paths(location: Path) -> Iterator[Path]:
    for part in ("cur", "new"):
        directory = location / part
        try:
            entries = sorted(directory.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.name.startswith(".") or entry.is_symlink():
                continue
            if entry.is_file():
                yield entry


def _key_from_filename(name: str) -> str:
    """The part of a Maildir file name that survives flag changes."""
    return name.split(":", 1)[0]


def _flags_from_filename(name: str) -> str:
    _head, marker, tail = name.partition(":2,")
    return tail if marker else ""


def iter_entries(folder: MailFolder) -> Iterator[RawMessage]:
    """Yield every stored message in *folder* with its search key."""
    if folder.folder_format == "mbox":
        yield from _iter_mbox_entries(folder)
        return
    for path in _maildir_paths(folder.root_path):
        try:
            blob = path.read_bytes()
        except OSError:
            continue
        yield RawMessage(
            _key_from_filename(path.name), blob, _flags_from_filename(path.name)
        )


def count_entries(folder: MailFolder) -> int:
    if folder.folder_format == "mbox":
        total = 0
        with folder.root_path.open("rb") as stream:
            for line in stream:
                if is_separator_line(line):
                    total += 1
        return total
    return sum(1 for _ in _maildir_paths(folder.root_path))


def fetch_entry(folder: MailFolder, message_key: str) -> RawMessage:
    """Load one message by the key a search returned, verifying it is current.

    For mbox the key encodes a byte offset plus a short hash of the header
    block, so a folder rewritten since the search is detected instead of
    silently returning whichever message now sits at that offset.  For a
    Maildir the key is the file name without its ``:2,...`` flag suffix,
    which mail programs rewrite as messages are read.
    """
    if folder.folder_format == "mbox":
        match = MESSAGE_KEY_RE.fullmatch(message_key)
        if not match:
            raise ArchiveLookupError(
                f"{message_key!r} is not a message id from mail_search"
            )
        offset, wanted = int(match.group(1)), match.group(2)
        chunks: list[bytes] = []
        with folder.root_path.open("rb") as stream:
            stream.seek(offset)
            if not is_separator_line(stream.readline()):
                raise ArchiveLookupError(
                    "this mbox file changed since the search "
                    "(no message starts there); search again"
                )
            for line in stream:
                if is_separator_line(line):
                    break
                chunks.append(_restore_from_line(line))
        blob = b"".join(chunks)
        if _fingerprint(header_block(blob)) != wanted:
            raise ArchiveLookupError(
                "this mbox file changed since the search "
                "(another message is there now); search again"
            )
        return RawMessage(message_key, blob, None)

    if not message_key or "/" in message_key or message_key in (".", ".."):
        raise ArchiveLookupError(f"{message_key!r} is not a message id from mail_search")
    for path in _maildir_paths(folder.root_path):
        if _key_from_filename(path.name) == message_key:
            return RawMessage(
                message_key,
                path.read_bytes(),
                _flags_from_filename(path.name),
            )
    raise ArchiveLookupError(
        f"no message {message_key!r} in folder {folder.folder_id!r} "
        "(it may have been moved or deleted)"
    )


def folded_text(text: str) -> str:
    """Lower-case *text* with accents removed, for forgiving matching."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(
        character for character in decomposed if not unicodedata.combining(character)
    ).casefold()

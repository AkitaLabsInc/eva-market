"""Pure IRC protocol and text helpers (standard library only).

Everything here is deterministic and socket-free, so the IRC client, the adapter, the
tools and the tests all share one definition of line parsing, IRC formatting, CTCP and
the 512-byte line limit (RFC 2812: 512 octets including CRLF).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

IRC_LINE_LIMIT = 512
"""Maximum size of one IRC line in bytes, including the trailing CRLF."""
MAX_HOSTNAME_BYTES = 63
"""DNS name limit; reserves room for the hostmask the server adds when relaying."""
DEFAULT_MESSAGE_LIMIT = 400
"""Default maximum bytes of message text per outgoing line."""
CTCP_DELIMITER = "\x01"
CHANNEL_PREFIXES = "#&+!"
MAX_NICK_LENGTH = 30
MAX_CHANNEL_LENGTH = 50

_ACTION_WRAPPER = "\x01ACTION \x01"

# mIRC colour codes: \x03 optionally followed by fg[,bg] (one or two digits each) and
# \x04 (hex colour) optionally followed by 6 hex digits, optionally + "," + 6 more.
_COLOUR_RE = re.compile(r"\x03(?:\d{1,2}(?:,\d{1,2})?)?")
_HEX_COLOUR_RE = re.compile(r"\x04(?:[0-9A-Fa-f]{6}(?:,[0-9A-Fa-f]{6})?)?")
# Everything else in the C0 range except \t (0x09), \n (0x0a); \r is normalised first.
_INBOUND_STRIP = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_OUTBOUND_STRIP = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

# Characters allowed in an IRC nick; used for word boundaries in mention detection.
_NICK_CHARS = r"A-Za-z0-9_\-\[\]\\`^{}|"


@dataclass(frozen=True)
class IrcLine:
    """One parsed IRC line: ``@tags :prefix COMMAND params... :trailing``."""

    prefix: str
    command: str
    params: tuple[str, ...]

    @property
    def nick(self) -> str:
        """The nick part of the prefix (``nick!user@host``), or ``""`` for a server prefix."""
        if not self.prefix or "!" not in self.prefix:
            return ""
        return self.prefix.split("!", 1)[0]

    @property
    def user(self) -> str:
        if not self.prefix or "!" not in self.prefix:
            return ""
        rest = self.prefix.split("!", 1)[1]
        return rest.split("@", 1)[0]

    @property
    def host(self) -> str:
        if not self.prefix or "!" not in self.prefix:
            return ""
        rest = self.prefix.split("!", 1)[1]
        return rest.split("@", 1)[1] if "@" in rest else ""

    @property
    def target(self) -> str:
        return self.params[0] if self.params else ""

    @property
    def text(self) -> str:
        return self.params[-1] if self.params else ""


def parse_line(raw: str) -> IrcLine | None:
    """Parse one IRC line (without or with its trailing CRLF); malformed input gives None.

    IRCv3 message tags (``@time=... ``) are stripped and ignored: the client never asks
    for the ``message-tags`` capability, but a bouncer may still attach them.
    """
    line = str(raw).rstrip("\r\n")
    if not line:
        return None
    if line.startswith("@"):
        head, space, rest = line.partition(" ")
        if not space:
            return None
        line = rest.lstrip(" ")
        if not line:
            return None
    prefix = ""
    if line.startswith(":"):
        space = line.find(" ")
        if space == -1:
            return None
        prefix = line[1:space]
        line = line[space + 1:].lstrip(" ")
        if not line:
            return None
    trailing = None
    if line.startswith(":"):
        head, trailing = "", line[1:]
    elif " :" in line:
        head, trailing = line.split(" :", 1)
    else:
        head = line
    parts = [part for part in head.split(" ") if part]
    if not parts:
        return None
    command = parts[0].upper()
    params = parts[1:]
    if trailing is not None:
        params.append(trailing)
    return IrcLine(prefix=prefix, command=command, params=tuple(params))


def irc_casefold(value: str) -> str:
    """RFC 1459 casemapping (``[ ] \\ ^`` match ``{ } | ~``), used for nick comparisons."""
    table = str.maketrans(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ[]\\^", "abcdefghijklmnopqrstuvwxyz{}|~"
    )
    return str(value or "").translate(table)


def is_channel(name: str) -> bool:
    """True for an IRC channel name (``#general``, ``&local``, ``+modeless``, ``!safe``)."""
    text = str(name or "")
    return (
        len(text) >= 2
        and text[0] in CHANNEL_PREFIXES
        and len(text) <= MAX_CHANNEL_LENGTH
        and not any(ch.isspace() or ord(ch) < 32 or ch in ",:" for ch in text)
    )


def is_valid_nick(nick: str) -> bool:
    """A conservative RFC 2812 nick check: no spaces, no control characters, 1..30 chars."""
    text = str(nick or "")
    if not (1 <= len(text) <= MAX_NICK_LENGTH):
        return False
    first = text[0]
    if not (first.isalpha() or first in "[]\\`_^{}|"):
        return False
    return all(ch.isalnum() or ch in "[]\\`_^{}|-" for ch in text)


def valid_target(target: str) -> bool:
    """Whether *target* can be a PRIVMSG destination: a channel name or a nick."""
    text = str(target or "")
    if not text or len(text) > MAX_CHANNEL_LENGTH:
        return False
    if any(ch.isspace() or ord(ch) < 33 for ch in text) or any(ch in ",:" for ch in text):
        return False
    if text[0] in CHANNEL_PREFIXES:
        return is_channel(text)
    return is_valid_nick(text)


# ── formatting ──────────────────────────────────────────────────────────────────


def strip_formatting(text: str) -> str:
    """Turn IRC-formatted text into plain text: drop colour/bold/italic/underline codes.

    Bold (``\\x02``), italic (``\\x1d``), underline (``\\x1f``), strikethrough (``\\x1e``),
    monospace (``\\x11``), reverse (``\\x16``), blink (``\\x06``) and reset (``\\x0f``) are
    removed with their code; colour codes (``\\x03`` mIRC digits, ``\\x04`` hex) are removed
    together with their arguments so no stray digits leak into the message text.
    """
    cleaned = _HEX_COLOUR_RE.sub("", str(text))
    cleaned = _COLOUR_RE.sub("", cleaned)
    cleaned = _INBOUND_STRIP.sub("", cleaned)
    return cleaned.replace("\t", " ").strip()


def sanitize_outbound(text: str) -> str:
    """Make text safe for an IRC line: normalise newlines and strip control/format codes.

    Newlines survive so :func:`split_message` can turn each line into its own PRIVMSG.
    """
    cleaned = str(text).replace("\r\n", "\n").replace("\r", "\n")
    return _OUTBOUND_STRIP.sub("", cleaned)


def parse_ctcp(text: str) -> tuple[str, str]:
    """Split a CTCP message: ``("ACTION", "waves")`` for ``\\x01ACTION waves\\x01``.

    Plain text and messages mixing text with a CTCP block return ``("", text)`` so the
    caller treats them as normal text. The verb is upper-cased and the body kept verbatim.
    """
    stripped = str(text).strip()
    if (
        len(stripped) >= 2
        and stripped.startswith(CTCP_DELIMITER)
        and stripped.endswith(CTCP_DELIMITER)
        and CTCP_DELIMITER not in stripped[1:-1]
    ):
        verb, separator, body = stripped[1:-1].partition(" ")
        verb = verb.strip().upper()
        if verb:
            return verb, body if separator else ""
    return "", str(text)


# ── outbound line budget and splitting ──────────────────────────────────────────


def line_text_budget(
    nick: str,
    user: str,
    target: str,
    *,
    command: str = "PRIVMSG",
    limit: int = IRC_LINE_LIMIT,
    host_bytes: int = MAX_HOSTNAME_BYTES,
) -> int:
    """Bytes available for message text so the relayed line stays within *limit* bytes.

    The server relays ``:nick!user@host PRIVMSG target :text\\r\\n``; the client does not
    know the hostname the server will stamp, so the budget reserves the DNS maximum.
    """
    prefix = f":{nick}!{user}@{'h' * max(1, host_bytes)}"
    overhead = (
        len(prefix.encode("utf-8"))
        + 1  # space before the command
        + len(str(command).encode("utf-8"))
        + 1  # space before the target
        + len(str(target).encode("utf-8"))
        + 2  # " :" before the trailing text
        + 2  # CRLF
    )
    return max(1, int(limit) - overhead)


def action_text_budget(text_budget: int) -> int:
    """Bytes available for the body inside ``\\x01ACTION ...\\x01``."""
    return max(1, int(text_budget) - len(_ACTION_WRAPPER.encode("utf-8")))


def _split_by_bytes(line: str, budget: int) -> list[str]:
    """Split one single-line string into chunks of at most *budget* UTF-8 bytes.

    Prefers the last space in the chunk (keeps words whole) unless that would throw away
    more than half the chunk; otherwise cuts on a character boundary so no multi-byte
    UTF-8 character is ever torn apart.
    """
    chunks: list[str] = []
    remaining = line
    while remaining:
        if len(remaining.encode("utf-8")) <= budget:
            chunks.append(remaining)
            break
        cut = 0
        used = 0
        for char in remaining:
            size = len(char.encode("utf-8"))
            if used + size > budget:
                break
            used += size
            cut += 1
        if cut == 0:  # budget smaller than one character — never loop forever
            cut = 1
        prefix = remaining[:cut]
        space = prefix.rfind(" ")
        if space >= max(1, cut // 2):
            piece = prefix[:space].rstrip()
            if piece:
                chunks.append(piece)
            remaining = remaining[space + 1:]
        else:
            chunks.append(prefix)
            remaining = remaining[cut:]
    return [chunk for chunk in chunks if chunk]


def split_message(text: str, budget: int) -> list[str]:
    """Split *text* into PRIVMSG-sized chunks: one per input line, each ≤ *budget* bytes.

    Empty lines are dropped (IRC has no empty message); every returned chunk is non-empty
    and its UTF-8 encoding is at most *budget* bytes.
    """
    limit = max(1, int(budget))
    chunks: list[str] = []
    normalised = str(text).replace("\r\n", "\n").replace("\r", "\n")
    for paragraph in normalised.split("\n"):
        stripped = paragraph.strip()
        if not stripped:
            continue
        chunks.extend(_split_by_bytes(stripped, limit))
    return [chunk for chunk in chunks if chunk.strip()]


# ── mentions (channel gating) ───────────────────────────────────────────────────


def mention_pattern(nick: str) -> re.Pattern[str]:
    """A whole-word, case-insensitive matcher for *nick* inside message text."""
    return re.compile(
        rf"(?<![{_NICK_CHARS}]){re.escape(str(nick))}(?![{_NICK_CHARS}])", re.IGNORECASE
    )


def strip_mention(text: str, nicks: tuple[str, ...] | list[str]) -> tuple[bool, str]:
    """Whether *text* addresses one of *nicks*, and the text with a leading address removed.

    ``eva: hello`` / ``eva, hello`` / ``eva hello`` → ``(True, "hello")``; ``hey eva`` →
    ``(True, "hey eva")``; ``evacuate`` → ``(False, original)``. A message that is only the
    address returns ``(True, "")`` and the caller decides what an empty prompt means.
    """
    source = str(text).strip()
    for nick in nicks:
        candidate = str(nick or "").strip()
        if not candidate or not mention_pattern(candidate).search(source):
            continue
        lead = re.compile(
            rf"^\s*@?{re.escape(candidate)}(?:[\s,:;>]+|$)", re.IGNORECASE
        )
        match = lead.match(source)
        if match:
            return True, source[match.end():].strip()
        return True, source
    return False, source


def alternate_nick(nick: str, attempt: int) -> str:
    """The *attempt*-th fallback nick after a 433 (nick in use): eva_, eva__, eva___…"""
    base = str(nick or "eva")[:MAX_NICK_LENGTH]
    if attempt <= 3:
        suffix = "_" * max(1, attempt)
    else:
        suffix = "_" + str(attempt)
    return (base[: MAX_NICK_LENGTH - len(suffix)] + suffix) or "eva_"


def format_duration(seconds: float) -> str:
    """Short human duration for status output (``4s``, ``3m12s``, ``2h05m``)."""
    total = int(max(0.0, float(seconds)))
    if total < 60:
        return f"{total}s"
    minutes, secs = divmod(total, 60)
    if minutes < 60:
        return f"{minutes}m{secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m"

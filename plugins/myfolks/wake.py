"""The wake word in chat apps, and a note for the AI. Both hooks run on every message, so a message
that doesn't match costs only in-memory string checks: no store, no decryption, no files, no logging.

The SDK integration lives in ``__init__.py``: ``gateway.before_dispatch`` rewrites a leading
wake word to ``/contacts ...`` (a slash command, so the message never reaches the model), and
``turn.before_start`` adds the AI note or blocks a ``/myfolks`` command that slipped through
while the session was busy.
"""

from __future__ import annotations

import re
import time
from typing import Callable, Optional

SETTING = "wake_word"
DEFAULT_WAKE_WORD = "myfolks"
AI_SETTING = "ai_tool"
REFRESH_SECONDS = 10.0
_AFTER_WORD = frozenset(" \t\n,:")


def clean_word(value) -> str:
    """The configured wake word, ready to compare. Empty turns the wake word off."""
    return str(value or "").strip().lstrip("/").strip().casefold()


def configured_word(services=None) -> str:
    """The wake word set in this Eva profile's plugin settings, or the default.

    Read-only label (used by the status API and the plugin's own replies); never raises.
    """
    try:
        if services is None:
            return DEFAULT_WAKE_WORD
        return clean_word(services.settings.get(SETTING, DEFAULT_WAKE_WORD))
    except Exception:
        return DEFAULT_WAKE_WORD


class Settings:
    """The wake word and AI switch, read once and refreshed at most every REFRESH_SECONDS."""

    def __init__(self, read: Callable, clock: Callable[[], float] = time.monotonic):
        self._read = read
        self._clock = clock
        self._checked = float("-inf")
        self.word = DEFAULT_WAKE_WORD
        self.ai_on = False
        self.mention = _mention_pattern(self.word)

    def current(self) -> "Settings":
        now = self._clock()
        if now - self._checked >= REFRESH_SECONDS:
            self._checked = now
            try:
                word = clean_word(self._read(SETTING, DEFAULT_WAKE_WORD))
                ai_on = bool(self._read(AI_SETTING, False))
            except Exception:
                return self
            if word != self.word:
                self.word, self.mention = word, _mention_pattern(word)
            self.ai_on = ai_on
        return self


def _mention_pattern(word: str) -> Optional[re.Pattern]:
    return re.compile(r"(?<!\w)" + re.escape(word) + r"(?!\w)", re.IGNORECASE) if word else None


def mention(text: str, word: str) -> bool:
    """Whether *word* appears as a word in *text*."""
    pattern = _mention_pattern(word)
    return bool(pattern and pattern.search(text or ""))


mentions = mention


def rewrite(text: str, word: str) -> Optional[str]:
    """The /contacts command for a message that starts with the wake word, or None."""
    if not word or not text:
        return None
    if text[0].isspace():
        text = text.lstrip()
    size = len(word)
    if text[:size].casefold() != word:
        return None
    rest = text[size:]
    if rest and rest[0] not in _AFTER_WORD:
        return None
    rest = rest.lstrip(" \t\n")
    if rest[:1] in (",", ":"):
        rest = rest[1:]
    return f"/contacts {rest.strip()}".rstrip()  # plain words such as "remember" are read by commands.py


COMMAND_NAMES = frozenset({"contacts", "myfolks"})


def command_args(text: str, word: str) -> Optional[str]:
    """What follows /contacts, /myfolks (also /contacts@bot) or the wake word, or None. Strings only."""
    if not text:
        return None
    if text[0] == "/" or (text[0].isspace() and text.lstrip()[:1] == "/"):
        head, _, rest = text.strip().partition(" ")
        name = head[1:].split("@", 1)[0].casefold()
        return rest.strip() if name in COMMAND_NAMES else None
    command = rewrite(text, word)
    return command[len("/contacts"):].strip() if command else None


def is_myfolks_command(text: str) -> bool:
    """Whether *text* is /myfolks or /contacts (also with a @bot suffix)."""
    stripped = (text or "").strip()
    if not stripped.startswith("/"):
        return False
    head = stripped.split(None, 1)[0]
    return head[1:].split("@", 1)[0].casefold() in COMMAND_NAMES


def text_of(message) -> str:
    """The text of a message that may be a string or a list of content parts."""
    if isinstance(message, str):
        return message
    if isinstance(message, list):
        return " ".join(
            part.get("text", "")
            for part in message
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
    return ""

"""Subprocess lifecycle manager for the google_meet bot.

One active meeting at a time, recorded in ``<plugin data dir>/meetings/.active.json``
(``pid, meeting_id, out_dir, url, started_at, session_id, log_path, mode``) so tool calls
across turns can find the bot. The bot is a detached subprocess reached via files only
(``<meeting-id>/status.json``, ``<meeting-id>/transcript.txt``), so the agent loop can't block.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from ._jsonfile import atomic_json_write, say_queue_lock

DEFAULT_GUEST_NAME = "Eva Agent"

# Env names kept from the parent process: what the bot's browser needs to start. Everything else
# (the launch profile's `.env` residue, provider keys, proxy settings) is left behind; the bot gets
# the served profile's home and only the HERMES_MEET_* values passed below.
_CHILD_ENV_KEEP = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "TMPDIR", "TMP", "TEMP",
    "LANG", "LC_ALL", "LC_CTYPE",
    "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS",
    "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "PYTHONPATH", "VIRTUAL_ENV",
    # browser backend selection for the child: NetBSD/FreeBSD use Selenium + system ChromeDriver,
    # and an operator may point at a non-default Chromium/ChromeDriver binary.
    "EVA_MEET_BROWSER_BACKEND", "EVA_MEET_CHROME", "EVA_MEET_CHROMEDRIVER",
    "EVA_MEET_CHROME_NO_SANDBOX",
})


def meetings_root(services) -> Path:
    """The plugin's own data directory for meetings (auth state, node registry, transcripts)."""
    return Path(services.data_dir) / "meetings"


def legacy_root(services) -> Path:
    """Where 0.6.0 and earlier kept the same files (``$HERMES_HOME/workspace/meetings``).

    Read-only fallback: a saved Google auth file or node registry from before the SDK port keeps
    working until the user writes a new one.
    """
    return Path(services.profile_home) / "workspace" / "meetings"


def auth_state_path(services) -> Path:
    path = meetings_root(services) / "auth.json"
    if not path.is_file():
        legacy = legacy_root(services) / "auth.json"
        if legacy.is_file():
            return legacy
    return path


def _active_file(services) -> Path:
    return meetings_root(services) / ".active.json"


def _read_active(services) -> Optional[dict[str, Any]]:
    p = _active_file(services)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _write_active(services, data: dict[str, Any]) -> None:
    atomic_json_write(_active_file(services), data)


def _pid_alive(pid: int) -> bool:
    """Whether *pid* is a running (not zombie) process. Never signals the target."""
    if not pid or pid <= 0:
        return False
    try:
        import psutil  # type: ignore
    except ImportError:
        psutil = None
    if psutil is not None:
        try:
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return False
        except getattr(psutil, "NoSuchProcess", ()):
            return False
        except Exception:
            pass
        return bool(psutil.pid_exists(pid))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _proc_start_time(pid: int) -> Optional[int]:
    """Linux start-time ticks from ``/proc/<pid>/stat`` field 22, or None off Linux."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    # The comm field can hold spaces and parentheses; everything after the last ')' is numeric.
    parts = raw.rsplit(")", 1)
    if len(parts) != 2:
        return None
    fields = parts[1].split()
    try:
        return int(fields[19])  # tail[0] is field 3 (state); field 22 is index 19
    except (IndexError, ValueError):
        return None


def _process_start_time(pid: int) -> Optional[int]:
    """A stable per-process start fingerprint for the PID-reuse guard, or None.

    Linux uses ``/proc`` ticks; elsewhere psutil's create time quantized to an int (centiseconds).
    Only values read on the same host are ever compared, so the differing units are irrelevant.
    """
    ticks = _proc_start_time(pid)
    if ticks is not None:
        return ticks
    try:
        import psutil  # type: ignore
        return round(psutil.Process(pid).create_time() * 100)
    except Exception:
        return None


def _kill(pid: int, sig) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, sig)


_NO_ACTIVE = {"ok": False, "reason": "no active meeting"}

# The bot runs as its own interpreter. An installed plugin is not an importable top-level package
# there, so the child mounts this directory as the package ``google_meet_plugin`` (its ``__init__``
# is not run: the bot needs none of the tool or CLI registration) and runs ``meet_bot`` as ``__main__``.
_BOT_BOOTSTRAP = (
    "import runpy, sys, types; pkg = types.ModuleType('google_meet_plugin'); pkg.__path__ = [sys.argv[1]]; "
    "sys.modules['google_meet_plugin'] = pkg; runpy.run_module('google_meet_plugin.meet_bot', run_name='__main__')"
)
_PYTHON_RE = re.compile(r"python(?:\d+(?:\.\d+)*)?w?(?:\.exe)?")


def _bot_argv() -> list[str]:
    return [sys.executable, "-P", "-c", _BOT_BOOTSTRAP, str(Path(__file__).resolve().parent)]


def _pid_is_recorded_bot(pid: int, record: dict[str, Any]) -> bool:
    """Whether *pid* is still the bot *record* started, so a pid the OS reused is never signalled.
    Start fingerprints are opaque host-native values, not wall-clock seconds; a record with one fails
    closed when the live value differs or cannot be read."""
    if not _pid_alive(pid):
        return False
    recorded_start = record.get("pid_start_time")
    if recorded_start is not None:
        return type(recorded_start) is int and _process_start_time(pid) == recorded_start
    # A record from before the fingerprint: match the exact bot argv, this plugin's bootstrap or a
    # bundled ``-m plugins.google_meet.meet_bot``. Another process merely mentioning meet_bot is left alone.
    import psutil  # type: ignore

    try:
        argv = psutil.Process(pid).cmdline()
    except Exception:
        return False
    if not argv or _PYTHON_RE.fullmatch(Path(argv[0]).name.lower()) is None:
        return False
    return argv[1:] in (_bot_argv()[1:], ["-m", "plugins.google_meet.meet_bot"])


def plugin_setting(services, key: str) -> str:
    """A string setting from the profile's ``plugins.entries.google-meet.settings`` ("" when unset)."""
    value = services.settings.get(key)
    return value.strip() if isinstance(value, str) else ""


def _child_env(services) -> dict[str, str]:
    """Child env for a bot acting FOR the served profile: the profile's home, none of the launch
    profile's .env residue, no inherited provider credentials (only the key resolved below)."""
    env = {name: value for name, value in os.environ.items() if name in _CHILD_ENV_KEEP}
    env["HERMES_HOME"] = str(services.profile_home)
    return env


def _realtime_key(services) -> str:
    """The OpenAI Realtime key from the profile's declared secrets (``HERMES_MEET_REALTIME_KEY``
    first, then ``OPENAI_API_KEY``)."""
    for name in ("HERMES_MEET_REALTIME_KEY", "OPENAI_API_KEY"):
        try:
            value = services.secrets.get(name)
        except ValueError:  # not declared in this manifest / profile
            value = None
        if value:
            return value
    return ""


def start(services, url: str, *, out_dir: Optional[Path] = None, headed: bool = False,
          auth_state: Optional[str] = None, guest_name: str = DEFAULT_GUEST_NAME,
          duration: Optional[str] = None, session_id: Optional[str] = None, mode: str = "transcribe",
          realtime_model: Optional[str] = None, realtime_voice: Optional[str] = None,
          realtime_instructions: Optional[str] = None, realtime_api_key: Optional[str] = None) -> dict[str, Any]:
    """Spawn the meet_bot subprocess for *url*, stopping any running bot first (one active meeting)."""
    from .meet_bot import _is_safe_meet_url, _meeting_id_from_url
    if not _is_safe_meet_url(url):
        return {"ok": False, "error": "refusing: only https://meet.google.com/ URLs are allowed. got: " + repr(url)}
    if _pid_alive(int((_read_active(services) or {}).get("pid", 0))):
        stopped = stop(services, reason="replaced by new meet_join")
        if stopped.get("stillAlive"):
            return {
                "ok": False,
                "error": stopped.get("reason") or "previous meeting worker is still shutting down",
                "stillAlive": bool(stopped.get("stillAlive")),
                "pid": stopped.get("pid"),
            }
    meeting_id = _meeting_id_from_url(url)
    out = out_dir or (meetings_root(services) / meeting_id)
    out.mkdir(parents=True, exist_ok=True)
    # Reset before spawning, not in the worker: callers can enqueue as soon as start returns.
    if mode == "realtime":
        queue = out / "say_queue.jsonl"
        with say_queue_lock(queue):
            queue.unlink(missing_ok=True)
    # Wipe stale files from a previous run of this meeting id.
    for name in ("transcript.txt", "status.json"):
        with contextlib.suppress(OSError):
            (out / name).unlink()
    env = _child_env(services)
    env.update({"HERMES_MEET_URL": url, "HERMES_MEET_OUT_DIR": str(out),
                "HERMES_MEET_GUEST_NAME": guest_name})
    env["_HERMES_MEET_CAPTION_LANGUAGE"] = plugin_setting(services, "caption_language")
    env["_HERMES_MEET_JOIN_NOTICE"] = plugin_setting(services, "join_notice")
    for value, var in (
        (headed and "1", "HERMES_MEET_HEADED"),
        (auth_state, "HERMES_MEET_AUTH_STATE"),
        (duration, "HERMES_MEET_DURATION"),
        (mode, "HERMES_MEET_MODE"),  # bot defaults to transcribe when unset
        (realtime_model, "HERMES_MEET_REALTIME_MODEL"),
        (realtime_voice, "HERMES_MEET_REALTIME_VOICE"),
        (realtime_instructions, "HERMES_MEET_REALTIME_INSTRUCTIONS")):
        if value:
            env[var] = value
    # Resolve the realtime key at SPAWN time in the parent, where the profile's declared secrets
    # are readable; the detached child inherits env, not the secret service.
    if not realtime_api_key:
        realtime_api_key = _realtime_key(services)
    if realtime_api_key:
        env["HERMES_MEET_REALTIME_KEY"] = realtime_api_key
    log_path = out / "bot.log"
    # Detach: stdout/stderr → log file, new session so parent signals don't propagate.
    with open(log_path, "ab", buffering=0) as log_fh:
        proc = subprocess.Popen(_bot_argv(),
                                stdin=subprocess.DEVNULL,
                                stdout=log_fh, stderr=subprocess.STDOUT, env=env,
                                start_new_session=True, close_fds=True)
    record = {"pid": proc.pid, "pid_start_time": _process_start_time(proc.pid),
              "meeting_id": meeting_id, "out_dir": str(out), "url": url,
              "started_at": time.time(), "session_id": session_id, "log_path": str(log_path), "mode": mode}
    _write_active(services, record)
    return {"ok": True, **record}


def status(services) -> dict[str, Any]:
    """Return the current meeting state, or ``{"ok": False, "reason": ...}``."""
    active = _read_active(services)
    if not active:
        return dict(_NO_ACTIVE)
    pid = int(active.get("pid", 0))
    alive = _pid_is_recorded_bot(pid, active) if pid else False

    status_path = Path(active.get("out_dir", "")) / "status.json"
    bot_status: dict[str, Any] = {}
    if status_path.is_file():
        try:
            bot_status = json.loads(status_path.read_text(encoding="utf-8-sig"))
        except Exception:
            pass

    return {
        "ok": True,
        "alive": alive,
        "pid": pid,
        "meetingId": active.get("meeting_id"),
        "url": active.get("url"),
        "startedAt": active.get("started_at"),
        "outDir": active.get("out_dir"),
        "sessionId": active.get("session_id"),
        **bot_status,
    }


def transcript(services, last: Optional[int] = None) -> dict[str, Any]:
    """Read the current transcript file (empty result if the bot hasn't written one yet)."""
    active = _read_active(services)
    if not active:
        return dict(_NO_ACTIVE)
    tp = Path(active.get("out_dir", "")) / "transcript.txt"
    if not tp.is_file():
        return {
            "ok": True,
            "meetingId": active.get("meeting_id"),
            "lines": [],
            "total": 0,
            "path": str(tp),
        }
    text = tp.read_text(encoding="utf-8-sig", errors="replace")
    all_lines = [ln for ln in text.splitlines() if ln.strip()]
    return {"ok": True, "meetingId": active.get("meeting_id"),
            "lines": all_lines[-last:] if last else all_lines, "total": len(all_lines), "path": str(tp)}


def enqueue_say(services, text: str) -> dict[str, Any]:
    """Append a ``say`` request to ``<out_dir>/say_queue.jsonl``.
    Refused when no meeting is active or the active bot is transcribe-only."""
    text = (text or "").strip()
    if not text:
        return {"ok": False, "reason": "text is required"}
    active = _read_active(services)
    if not active:
        return dict(_NO_ACTIVE)
    if active.get("mode") != "realtime":
        return {"ok": False, "reason": ("active meeting is in transcribe mode — pass mode='realtime' "
                                        "to meet_join to enable agent speech")}
    out_dir = Path(active.get("out_dir", ""))
    if not out_dir.is_dir():
        return {"ok": False, "reason": f"out_dir missing: {out_dir}"}
    queue_path = out_dir / "say_queue.jsonl"
    entry = {"id": uuid.uuid4().hex[:12], "text": text}
    with say_queue_lock(queue_path), queue_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return {"ok": True, "meetingId": active.get("meeting_id"), "enqueued_id": entry["id"],
            "queue_path": str(queue_path)}


def stop(services, *, reason: str = "requested") -> dict[str, Any]:
    """SIGTERM the active bot (SIGKILL after 10s), clearing the active pointer only once shutdown completes."""
    active = _read_active(services)
    if not active:
        return dict(_NO_ACTIVE)
    pid = int(active.get("pid", 0))
    out_dir = active.get("out_dir")
    if _pid_is_recorded_bot(pid, active):
        _kill(pid, signal.SIGTERM)
        for _ in range(20):
            if not _pid_is_recorded_bot(pid, active):
                break
            time.sleep(0.5)
        else:
            if _pid_is_recorded_bot(pid, active):
                _kill(pid, signal.SIGKILL)  # POSIX-only plugin (linux/macos/netbsd/freebsd)
                for _ in range(10):
                    if not _pid_is_recorded_bot(pid, active):
                        break
                    time.sleep(0.2)
                else:
                    # Retain active.json while the worker is still alive so later start/stop calls keep tracking it.
                    return {
                        "ok": False,
                        "stillAlive": True,
                        "pid": pid,
                        "reason": "active meeting worker did not exit before stop deadline",
                        "meetingId": active.get("meeting_id"),
                        "transcriptPath": str(Path(out_dir) / "transcript.txt") if out_dir else None,
                    }
    _active_file(services).unlink(missing_ok=True)
    return {"ok": True, "reason": reason, "meetingId": active.get("meeting_id"),
            "transcriptPath": str(Path(out_dir) / "transcript.txt") if out_dir else None}

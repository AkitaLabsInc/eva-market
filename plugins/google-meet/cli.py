"""CLI actions for the google_meet plugin (``eva meet <subcommand>``).

  setup / install — preflight and install prerequisites
  auth            — open a browser to sign into Google, save storage state
  join <url>      — join a Meet URL (locally or on a remote node)
  status / transcript / say / stop — drive the active bot
  node            — remote node host management (see node/cli.py)
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

from hermes_sdk import CliContext, CliResult

from . import process_manager as pm
from ._jsonfile import atomic_json_write
from .meet_bot import _is_safe_meet_url, chromium_executable
from .node import cli as node_cli
from .tools import resolve_node


def _auth_state_path(services) -> Path:
    return pm.auth_state_path(services)


def _describe_saved_auth(auth_path: Path) -> str:
    """Summarize saved Google auth file presence without claiming live session validity or echoing secrets."""
    if not auth_path.is_file():
        return "not saved — run: eva meet auth"
    try:
        data = json.loads(auth_path.read_text(encoding="utf-8-sig"))
    except Exception:
        return f"saved file unreadable or invalid JSON ({auth_path}) — re-run: eva meet auth"
    cookies = data.get("cookies") if isinstance(data, dict) else None
    if not isinstance(cookies, list) or not cookies:
        return f"saved file missing cookies ({auth_path}) — re-run: eva meet auth"
    return (
        f"saved ({auth_path}; file present, live session validity not verified — "
        "re-run `eva meet auth` if Meet asks to verify your account)"
    )


def _json_result(res: dict) -> CliResult:
    return CliResult(json.dumps(res, indent=2), 0 if res.get("ok") else 1)


# ── setup / install ────────────────────────────────────────────────────────────

def cmd_setup(ctx: CliContext, args) -> CliResult:
    services = ctx.services
    lines = ["google_meet preflight", "---------------------"]
    system = platform.system()
    system_ok = system in {"Linux", "Darwin"}
    lines.append(f"  platform       : {system}  [{'ok' if system_ok else 'unsupported'}]")
    pw_ok = importlib.util.find_spec("playwright") is not None
    lines.append("  playwright     : " + ("installed" if pw_ok else "NOT installed — run: eva meet install"))
    chromium_ok, chromium_msg = False, "unknown"
    if pw_ok:
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                exe = chromium_executable() or p.chromium.executable_path
            chromium_ok = bool(exe and Path(exe).exists())
            chromium_msg = f"ok ({exe})" if chromium_ok else "not installed — run: eva meet install"
        except Exception as e:
            chromium_msg = f"probe failed: {e}"
    lines.append(f"  chromium       : {chromium_msg}")
    auth_path = _auth_state_path(services)
    lines.append("  google auth    : " + _describe_saved_auth(auth_path))
    all_ok = system_ok and pw_ok and chromium_ok
    lines.append("")
    lines.append("ready. Join a meeting:  eva meet join https://meet.google.com/abc-defg-hij" if all_ok
                 else "not ready yet — fix the items above.")
    return CliResult("\n".join(lines), 0 if all_ok else 1)


def _confirm(ctx: CliContext, prompt: str) -> bool:
    """Ask the user at the terminal; a non-interactive invocation answers no."""
    if ctx.ui is None or not ctx.interactive:
        return False
    return bool(ctx.ui.confirm(prompt, default=False))


def _run_pkgs(ctx: CliContext, prompt: str, cmd: list[str], fail_msg: str, *, assume_yes: bool,
              lines: list[str]) -> None:
    """Confirm (unless --yes) then run a package-manager command, reporting failure."""
    if not (assume_yes or _confirm(ctx, prompt)):
        lines.append("  skipped (you can run it manually later)")
        return
    lines.append(f"  $ {' '.join(cmd)}")
    if subprocess.run(cmd, check=False, stdin=None).returncode != 0:
        lines.append(fail_msg)


def cmd_install(ctx: CliContext, args) -> CliResult:
    """Python dependencies + Playwright Chromium; ``--realtime`` adds platform audio tools.
    Prompts before system package-manager invocations unless ``--yes``."""
    realtime = bool(args.get("realtime"))
    assume_yes = bool(args.get("yes"))
    system = platform.system()
    if system not in {"Linux", "Darwin"}:
        return CliResult(f"google_meet install: {system} is not supported (linux/macos only)", 1)

    lines = ["google_meet install", "-------------------"]
    lines.append("\n[1/3] Python dependencies (installed with the plugin)")
    missing = [name for name in ("playwright", "websockets") if importlib.util.find_spec(name) is None]
    if missing:
        lines.append(f"  missing: {', '.join(missing)} — run: eva pm repair, then restart Eva")
        return CliResult("\n".join(lines), 1)
    lines.append("  ok")
    lines.append("\n[2/3] Chromium (downloaded by Playwright)")
    try:
        completed = subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=False)
    except Exception as exc:
        lines.append(f"  Chromium install failed: {exc}")
        return CliResult("\n".join(lines), 1)
    if completed.returncode != 0:
        lines.append(f"  Chromium install failed (exit {completed.returncode}) — run: "
                     "python -m playwright install chromium")
        return CliResult("\n".join(lines), 1)
    lines.append("  ok")
    if not realtime:
        lines.append("\n[3/3] skipped (pass --realtime to install audio tooling too)")
    else:
        lines.append("\n[3/3] realtime audio deps")
        if system == "Linux":
            if shutil.which("paplay") and shutil.which("pactl"):
                lines.append("  pulseaudio-utils already installed.")
            else:
                _run_pkgs(ctx, "  install pulseaudio-utils with apt-get, as root?",
                          ["sudo", "apt-get", "install", "-y", "pulseaudio-utils"],
                          "  apt install failed — install pulseaudio-utils manually",
                          assume_yes=assume_yes, lines=lines)
        elif system == "Darwin":
            try:
                have_bh = "BlackHole" in subprocess.check_output(
                    ["system_profiler", "SPAudioDataType"], text=True, encoding="utf-8", errors="replace",
                    stdin=subprocess.DEVNULL)
            except Exception:
                have_bh = False
            needs = [pkg for pkg, have in (("blackhole-2ch", have_bh), ("ffmpeg", shutil.which("ffmpeg"))) if not have]
            if not needs:
                lines.append("  BlackHole and ffmpeg already installed.")
            elif not shutil.which("brew"):
                lines.append("  missing: " + ", ".join(needs) + "\n"
                             "  install Homebrew first (https://brew.sh) or install the packages manually.")
            else:
                _run_pkgs(ctx, f"  install via brew: {' '.join(needs)}?", ["brew", "install", *needs],
                          "  brew install failed — install them manually", assume_yes=assume_yes, lines=lines)
            lines.append("\n  NOTE: macOS does not auto-route audio. Open\n    System Settings → Sound → "
                         "Input\n  and select 'BlackHole 2ch' before starting a realtime meeting.\n  "
                         "Eva will not switch your default input for you.")
    lines.append("\ndone. verify with: eva meet setup")
    return CliResult("\n".join(lines), 0)


# ── auth ───────────────────────────────────────────────────────────────────────

_SIGN_IN_URL = "https://accounts.google.com/"
_COOKIE_FLUSH_S = 32  # Chromium writes new cookies to disk every 30 s, and not when it is told to quit


def _sign_in_browser(pw) -> str:
    """The browser to sign in with: Google Chrome when installed, else Chromium."""
    mac_chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    return (shutil.which("google-chrome") or shutil.which("google-chrome-stable")
            or (str(mac_chrome) if mac_chrome.is_file() else None)
            or chromium_executable() or pw.chromium.executable_path)


def cmd_auth(ctx: CliContext, args) -> CliResult:
    """Let the user sign in to Google in an ordinary browser window, then save its storage_state.

    Google refuses a sign-in inside a browser that Playwright drives ("This browser or app may not be
    secure", #703). So the window is started like any other, on an empty profile of its own, and
    Playwright only opens that profile afterwards, to read the session out of it."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return CliResult("playwright is not installed. Run: eva meet install", 1)
    path = _auth_state_path(ctx.services)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        # mkdtemp makes the profile 0700; it holds the signed-in session until it is deleted here.
        with tempfile.TemporaryDirectory(prefix=".sign-in-", dir=path.parent, ignore_cleanup_errors=True) as profile, \
                sync_playwright() as pw:
            browser = _sign_in_browser(pw)
            # Playwright always uses these two; the window needs them too, or its cookies cannot be read back.
            args = [browser, f"--user-data-dir={profile}", "--password-store=basic", "--use-mock-keychain",
                    "--no-first-run", "--no-default-browser-check"]
            if sys.platform == "linux" and "chrom" in Path(browser).name and "google-chrome" not in browser:
                args.append("--no-sandbox")  # a downloaded Chromium has no setuid sandbox; the bot runs it this way too
            ctx.echo("opening a browser window with an empty profile. Sign in to Google there, then return here.")
            window = subprocess.Popen([*args, _SIGN_IN_URL], stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                if ctx.ui is not None:
                    with contextlib.suppress(Exception):
                        ctx.ui.ask("press Enter after you've signed in (this closes the window) ...")
                if window.poll() is None:
                    ctx.echo("saving the session, about half a minute ...")
                    time.sleep(_COOKIE_FLUSH_S)
            finally:
                if window.poll() is None:
                    window.terminate()
                try:
                    window.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    window.kill()
                    window.wait()
            context = pw.chromium.launch_persistent_context(profile, executable_path=browser, headless=True)
            state = context.storage_state()
            context.close()
    except Exception as e:
        return CliResult(f"auth failed: {e}", 1)
    if not any(c.get("name") == "SID" and str(c.get("domain", "")).endswith("google.com") for c in state["cookies"]):
        return CliResult("no Google sign-in found in that window, so nothing was saved. Run `eva meet auth` again "
                         "on a machine with a desktop, and press Enter only once your Google account page shows.", 1)
    # Session cookies = a full Google sign-in: never write them at umask.
    atomic_json_write(path, state, mode=0o600)
    return CliResult(f"saved to {path}. you can now run: eva meet join <url>", 0)


# ── join / status / transcript / say / stop ───────────────────────────────────

def _remote(services, node: str, op: str, call) -> CliResult:
    """Run *call(client)* against the registered node *node* and print the result."""
    try:
        client, name = resolve_node(services, node)
    except ImportError as e:
        return CliResult(f"node module unavailable: {e}", 1)
    if client is None:
        return CliResult(f"no registered node matches {node!r}", 1)
    try:
        res = call(client)
    except Exception as e:
        return CliResult(f"remote {op} failed: {e}", 1)
    return _json_result({"node": name, **res})


def cmd_join(ctx: CliContext, args) -> CliResult:
    services = ctx.services
    url = args.get("url") or ""
    guest_name = args.get("guest_name") or ""
    duration = args.get("duration")
    headed = bool(args.get("headed"))
    mode = args.get("mode") or "transcribe"
    node = args.get("node")
    if not _is_safe_meet_url(url):
        return CliResult(f"refusing: not a meet.google.com URL: {url}", 2)
    guest_name = (guest_name or "").strip() or pm.plugin_setting(services, "guest_name") or pm.DEFAULT_GUEST_NAME
    if node:
        return _remote(services, node, "start_bot", lambda c: c.start_bot(
            url=url, guest_name=guest_name, duration=duration, headed=headed, mode=mode))
    auth = _auth_state_path(services)
    return _json_result(pm.start(services, url=url, headed=headed, guest_name=guest_name, duration=duration,
                                 auth_state=str(auth) if auth.is_file() else None, mode=mode,
                                 session_id=None))


def cmd_status(ctx: CliContext, args) -> CliResult:
    return _json_result(pm.status(ctx.services))


def cmd_transcript(ctx: CliContext, args) -> CliResult:
    last = args.get("last")
    res = pm.transcript(ctx.services, last=int(last) if last is not None else None)
    if not res.get("ok"):
        return _json_result(res)
    return CliResult("\n".join(res.get("lines", [])), 0)


def cmd_say(ctx: CliContext, args) -> CliResult:
    text = args.get("text") or ""
    node = args.get("node")
    if not text.strip():
        return CliResult("refusing: empty text", 2)
    if node:
        return _remote(ctx.services, node, "say", lambda c: c.say(text))
    return _json_result(pm.enqueue_say(ctx.services, text))


def cmd_stop(ctx: CliContext, args) -> CliResult:
    return _json_result(pm.stop(ctx.services, reason="eva meet stop"))


def meet_group(ctx: CliContext, args) -> CliResult:
    """``eva meet`` without a subcommand prints the available actions."""
    return CliResult("usage: eva meet {setup,install,auth,join,status,transcript,say,stop,node}", 2)


# Re-exported so ``eva meet node ...`` declarations in __init__.py have one import site.
node_run = node_cli.node_run
node_list = node_cli.node_list
node_approve = node_cli.node_approve
node_remove = node_cli.node_remove
node_ping = node_cli.node_ping
node_group = node_cli.node_group

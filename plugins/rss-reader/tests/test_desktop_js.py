"""Desktop reader bundle checks (static; run ``node --check`` separately)."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _js() -> str:
    return (ROOT / "desktop" / "plugin.js").read_text(encoding="utf-8")


def test_reader_uses_sdk_rest_and_events():
    js = _js()
    assert '} from "@hermes/plugin-sdk";' in js
    assert "var rssRest = null;" in js
    assert 'rssRest = typeof ctx.rest === "function" ? ctx.rest : null;' in js
    assert 'onEvent("plugin.rss-reader.command"' in js
    assert 'onEvent("plugin.rss-reader.preview"' in js
    for route in (
        "/feed",
        "/reddit",
        "/article",
        "/preview",
        "/grading-skill",
        "/command-result",
        "/tools-enabled",
        "/preference-file",
        "/reddit-service/status",
        "/reddit-service/check",
    ):
        assert f'rssRest("{route}"' in js or f'rssRest(`{route}' in js, route


def test_reader_features_survive():
    js = _js()
    for needle in (
        "Popular starters",
        "Popular Reddit",
        'className: "rss-subscribe-pill"',
        "function expandSubscribeUrl",
        "async function runLearnInterests",
        "Search, or provide RSS or Atom URL, or r/name Reddit community",
        "https://www.reddit.com/r/",
        "async function readGradingSkill",
        "async function syncGradingTags",
        "async function ensureGradingSkill",
        "function parseFeed",
    ):
        assert needle in js, needle


def test_reader_has_no_shell_exec_transport():
    js = _js()
    for forbidden in (
        "Test-Path -LiteralPath",
        "Get-Content -Raw -LiteralPath",
        "Resolve-DnsName",
        "GzipStream",
        "python -c",
        "pythonLiteral",
        "gzip -c",
        "cut -c",
        "powershell.exe",
        "EncodedCommand",
        "shell.exec",
        "'$env:TEMP'",
        "echo %OS%",
        "echo %TEMP%",
        "child_process",
    ):
        assert forbidden not in js, forbidden


def test_reader_is_rebranded_for_eva_and_keeps_storage_keys():
    js = _js()
    # User-visible branding.
    assert "Eva RSS" in js
    assert "EvaRSS/0.2" in js
    assert "Register Eva Tools" in js
    assert "eva auth add rss-reader:reddit" in js
    assert "Eva desktop" in js
    assert "Hermes " not in js
    assert "hermes auth" not in js
    assert "https://github.com/apoapostolov/hermes-agent-awesome-plugins" not in js
    assert "https://github.com/AkitaLabsInc/eva-market" in js
    # Internal event names and CSS moved to eva-rss.
    assert "eva-rss-library-changed" in js
    assert "eva-rss-ticker-preview" in js
    assert "eva-rss-select-article" in js
    assert "hermes-rss-library-changed" not in js
    assert ".eva-rss" in js
    # Persisted data stays readable after the upgrade: the IndexedDB name and
    # the old settings key are still accepted.
    assert 'indexedDB.open("hermes-rss-library", 1)' in js
    assert "stored.registerHermesTools === true" in js
    # The desktop's own theme attribute is host-owned, not the plugin's.
    assert 'data-hermes-mode="dark"' in js

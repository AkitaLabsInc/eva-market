"""Account quota: /copilot_internal/user payloads mapped to the SDK's AccountUsage."""

from __future__ import annotations

import time

import pytest

from hermes_sdk.models import AccountUsage

GH_USER = "ghu_" + "u" * 36

SNAPSHOT = {
    "copilot_plan": "individual",
    "quota_reset_date_utc": "2030-01-31T00:00:00Z",
    "quota_snapshots": {
        "premium_interactions": {
            "entitlement": 300, "remaining": 250, "percent_remaining": 83.3,
            "unlimited": False, "has_quota": True, "overage_permitted": True, "overage_count": 2,
        },
        "chat": {"unlimited": True, "has_quota": True},
        "completions": {"entitlement": 1000, "remaining": 1000, "has_quota": True},
    },
}


def _by_label(usage: AccountUsage):
    return {window.label: window for window in usage.windows}


def test_quota_snapshots_map_to_account_usage_windows(mods):
    usage = mods("copilot.usage").build_copilot_account_usage(SNAPSHOT)
    assert isinstance(usage, AccountUsage)
    assert usage.provider == "copilot" and usage.title == "GitHub Copilot"
    assert usage.plan == "Individual"
    assert usage.fetched_at <= time.time()
    windows = _by_label(usage)
    assert set(windows) == {"Premium requests", "Completions"}  # chat is unlimited, not a window

    premium = windows["Premium requests"]
    assert premium.used_percent == pytest.approx(16.7)
    assert premium.scope == "model"
    assert premium.detail == "250/300 remaining"
    assert premium.reset_at == 1896048000.0  # 2030-01-31T00:00:00Z

    completions = windows["Completions"]
    assert completions.used_percent == 0.0
    assert completions.scope == "model"

    assert "Quota remaining: Premium requests 250/300 • Completions 1000/1000" in usage.details
    assert "Unlimited: Chat" in usage.details
    assert "Overage: enabled (2 used)" in usage.details
    assert usage.model_shares == ()


def test_chat_quota_window_is_account_scoped(mods):
    payload = {"quota_snapshots": {"chat": {"entitlement": 50, "remaining": 10, "has_quota": True}}}
    usage = mods("copilot.usage").build_copilot_account_usage(payload)
    (window,) = usage.windows
    assert window.label == "Chat" and window.scope == "account"
    assert window.used_percent == 80.0
    assert window.detail == "10/50 remaining"


def test_legacy_monthly_quotas_still_normalize(mods):
    payload = {"monthly_quotas": {"chat": 500}, "limited_user_quotas": {"chat": 100},
               "limited_user_reset_date": "2030-01-01"}
    usage = mods("copilot.usage").build_copilot_account_usage(payload)
    (window,) = usage.windows
    assert window.used_percent == 80.0
    assert window.reset_at == 1893456000.0


def test_empty_or_disabled_payloads_yield_no_usage(mods):
    usage = mods("copilot.usage")
    assert usage.build_copilot_account_usage({}) is None
    assert usage.build_copilot_account_usage(None) is None
    assert usage.build_copilot_account_usage({"quota_snapshots": {"chat": {"has_quota": False}}}) is None


def test_zero_entitlement_buckets_are_dropped(mods):
    payload = {"quota_snapshots": {"premium_interactions": {"entitlement": 0, "remaining": 0}}}
    assert mods("copilot.usage").build_copilot_account_usage(payload) is None


# ── the profile's fetch_account_usage hook ──

def test_fetch_account_usage_queries_github_with_the_raw_token(copilot, http):
    calls = http(SNAPSHOT)
    usage = copilot.fetch_account_usage(base_url="https://api.githubcopilot.com", api_key=GH_USER)
    assert isinstance(usage, AccountUsage)
    (call,) = calls
    assert call["url"] == "https://api.github.com/copilot_internal/user"
    assert call["headers"]["Authorization"] == f"token {GH_USER}"
    assert call["headers"]["Editor-Version"] == "vscode/1.104.1"
    assert call["headers"]["X-GitHub-Api-Version"] == "2026-08-01"


def test_fetch_account_usage_resolves_the_env_token_when_no_key_is_given(make_profiles, http):
    copilot, _ = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER})
    http(SNAPSHOT)
    usage = copilot.fetch_account_usage(base_url="https://api.githubcopilot.com")
    assert usage is not None and usage.provider == "copilot"


def test_fetch_account_usage_matches_an_exchanged_session_token(make_profiles, http, mods):
    copilot, _ = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER})
    credentials = mods("copilot.credentials")
    fingerprint = credentials._token_fingerprint(GH_USER)
    credentials._jwt_cache[fingerprint] = ("tid=live-session", time.time() + 1800, None)
    calls = http(SNAPSHOT)
    assert copilot.fetch_account_usage(api_key="tid=live-session") is not None
    assert calls[0]["headers"]["Authorization"] == f"token {GH_USER}"


def test_fetch_account_usage_will_not_guess_another_accounts_token(copilot, http):
    calls = http()
    assert copilot.fetch_account_usage(api_key="tid=unrelated") is None
    assert calls == []


def test_github_models_routes_have_no_copilot_quota(copilot, http):
    calls = http()
    assert copilot.fetch_account_usage(base_url="https://models.github.ai", api_key=GH_USER) is None
    assert calls == []


def test_fetch_account_usage_without_any_token_returns_none(copilot, http):
    calls = http()
    assert copilot.fetch_account_usage(api_key="", base_url="https://api.githubcopilot.com") is None
    assert calls == []

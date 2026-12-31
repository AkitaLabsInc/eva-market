"""Credential resolution, the GitHub → Copilot token exchange, refresh, pool seeding and hints."""

from __future__ import annotations

import json
import stat
import time

import pytest

GH_USER = "ghu_" + "u" * 36
GH_OAUTH = "gho_" + "o" * 36
GH_PAT = "github_pat_" + "p" * 30
GH_CLASSIC = "ghp_" + "x" * 36


def _exchange_reply(**over):
    payload = {"token": "tid=acct;exp=9999999999;proxy-ep=proxy.enterprise.githubcopilot.com",
               "expires_at": time.time() + 1800}
    payload.update(over)
    return payload


# ── token validation ──

@pytest.mark.parametrize("token", [GH_USER, GH_OAUTH, GH_PAT])
def test_supported_token_families_validate(token, mods):
    credentials = mods("copilot.credentials")
    assert credentials.validate_copilot_token(token) == (True, "OK")


@pytest.mark.parametrize("token", ["", "   ", GH_CLASSIC, "ghx_123", "random-string"])
def test_unsupported_tokens_are_rejected(token, mods):
    credentials = mods("copilot.credentials")
    ok, message = credentials.validate_copilot_token(token)
    assert ok is False and message


def test_classic_pat_message_names_the_supported_alternatives(mods):
    credentials = mods("copilot.credentials")
    _ok, message = credentials.validate_copilot_token(GH_CLASSIC)
    assert "ghp_*" in message and "COPILOT_GITHUB_TOKEN" in message and "github_pat_" in message


# ── env token resolution order ──

def test_first_supported_env_token_wins_in_copilot_cli_order(make_profiles):
    copilot, _ = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER, "GH_TOKEN": GH_OAUTH, "GITHUB_TOKEN": GH_PAT})
    from eva_github_copilot_plugin.copilot.credentials import resolve_copilot_token

    assert resolve_copilot_token(copilot._services.secrets) == (GH_USER, "COPILOT_GITHUB_TOKEN")


def test_gh_token_and_github_token_fallbacks(make_profiles):
    from eva_github_copilot_plugin.copilot.credentials import resolve_copilot_token

    copilot, _ = make_profiles({"GH_TOKEN": GH_OAUTH, "GITHUB_TOKEN": GH_PAT})
    assert resolve_copilot_token(copilot._services.secrets) == (GH_OAUTH, "GH_TOKEN")
    copilot, _ = make_profiles({"GITHUB_TOKEN": GH_PAT})
    assert resolve_copilot_token(copilot._services.secrets) == (GH_PAT, "GITHUB_TOKEN")


def test_unsupported_env_token_is_skipped_with_a_warning(make_profiles, caplog):
    from eva_github_copilot_plugin.copilot.credentials import resolve_copilot_token

    copilot, _ = make_profiles({"COPILOT_GITHUB_TOKEN": GH_CLASSIC})
    with caplog.at_level("WARNING"):
        assert resolve_copilot_token(copilot._services.secrets) == ("", "")
    assert "not supported" in caplog.text


# ── token exchange ──

def test_exchange_posts_the_raw_token_and_derives_the_enterprise_host(mods, http):
    credentials = mods("copilot.credentials")
    calls = http(_exchange_reply())
    api_token, expires_at, base_url = credentials.exchange_copilot_token(GH_USER)
    assert api_token.startswith("tid=acct")
    assert expires_at > time.time()
    assert base_url == "https://api.enterprise.githubcopilot.com"
    (call,) = calls
    assert call["url"] == "https://api.github.com/copilot_internal/v2/token"
    assert call["headers"]["Authorization"] == f"token {GH_USER}"
    assert call["headers"]["Editor-Version"] == "vscode/1.104.1"
    assert call["max_bytes"] == 64 * 1024


def test_exchange_prefers_endpoints_api_over_proxy_ep(mods, http):
    credentials = mods("copilot.credentials")
    http(_exchange_reply(endpoints={"api": "https://api.business.githubcopilot.com/"}))
    _token, _exp, base_url = credentials.exchange_copilot_token(GH_USER)
    assert base_url == "https://api.business.githubcopilot.com"


def test_exchange_uses_copilot_gh_host_for_ghe_tokens(mods, http):
    credentials = mods("copilot.credentials")
    calls = http(_exchange_reply(endpoints={}))
    credentials.exchange_copilot_token(GH_USER, secrets=_Secrets({"COPILOT_GH_HOST": "acme.ghe.com"}))
    assert calls[0]["url"] == "https://api.acme.ghe.com/copilot_internal/v2/token"


def test_exchange_result_is_cached_in_process(mods, http):
    credentials = mods("copilot.credentials")
    calls = http(_exchange_reply())
    first = credentials.exchange_copilot_token(GH_USER)
    second = credentials.exchange_copilot_token(GH_USER)
    assert first == second and len(calls) == 1


def test_exchange_persists_the_jwt_under_the_data_dir_with_owner_only_mode(mods, http, make_profiles, tmp_path):
    credentials = mods("copilot.credentials")
    copilot, _ = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER})
    data_dir = copilot._services.data_dir
    http(_exchange_reply())
    credentials.exchange_copilot_token(GH_USER, data_dir=data_dir)

    store = data_dir / ".copilot_jwt.json"
    assert store.is_file()
    assert stat.S_IMODE(store.stat().st_mode) == 0o600
    stored = json.loads(store.read_text())
    (entry,) = stored.values()
    assert entry["api_token"].startswith("tid=acct")
    assert entry["base_url"] == "https://api.enterprise.githubcopilot.com"


def test_a_restart_reuses_the_persisted_jwt_without_a_request(mods, http, make_profiles):
    credentials = mods("copilot.credentials")
    copilot, _ = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER})
    data_dir = copilot._services.data_dir
    calls = http(_exchange_reply())
    token, _exp, base_url = credentials.exchange_copilot_token(GH_USER, data_dir=data_dir)

    credentials._jwt_cache.clear()  # a fresh process
    again = credentials.exchange_copilot_token(GH_USER, data_dir=data_dir)
    assert again == (token, again[1], base_url)
    assert len(calls) == 1


def test_a_permanent_rejection_is_not_retried_and_is_negatively_cached(mods, http):
    credentials = mods("copilot.credentials")

    class Rejected(OSError):
        code = 401

    calls = http(Rejected("unauthorized"))
    with pytest.raises(ValueError):
        credentials.exchange_copilot_token(GH_USER)
    assert len(calls) == 1
    with pytest.raises(ValueError, match="recently failed"):
        credentials.exchange_copilot_token(GH_USER)
    assert len(calls) == 1


def test_a_transient_failure_is_retried_three_times(mods, http):
    credentials = mods("copilot.credentials")
    calls = http(*[OSError("network blip") for _ in range(3)])
    with pytest.raises(ValueError, match="after 3 attempts"):
        credentials.exchange_copilot_token(GH_USER)
    assert len(calls) == 3


def test_fine_grained_pat_is_never_exchanged(mods, make_services):
    credentials = mods("copilot.credentials")
    services = make_services({"COPILOT_GITHUB_TOKEN": GH_PAT})
    # The autouse guard would fail any request; the PAT path must not make one.
    assert credentials.get_copilot_api_token(GH_PAT, secrets=services.secrets) == (GH_PAT, None)


def test_failed_exchange_falls_back_to_the_raw_token(mods, http):
    credentials = mods("copilot.credentials")
    http(*[OSError("offline") for _ in range(3)])
    assert credentials.get_copilot_api_token(GH_USER) == (GH_USER, None)


def test_failed_exchange_on_a_ghe_host_routes_to_its_copilot_api(mods, http):
    credentials = mods("copilot.credentials")
    http(*[OSError("offline") for _ in range(3)])
    secrets = _Secrets({"COPILOT_GH_HOST": "acme.ghe.com"})
    assert credentials.get_copilot_api_token(GH_USER, secrets=secrets) == (GH_USER, "https://copilot-api.acme.ghe.com")


# ── profile credential hooks ──

def test_resolve_api_key_secret_exchanges_the_env_token(make_profiles, http):
    copilot, _ = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER})
    calls = http(_exchange_reply())
    token, source = copilot.resolve_api_key_secret()
    assert token.startswith("tid=acct") and source == "COPILOT_GITHUB_TOKEN"
    assert len(calls) == 1


def test_resolve_api_key_secret_works_from_gh_token_only(make_profiles, http):
    copilot, _ = make_profiles({"GH_TOKEN": GH_OAUTH})
    http(_exchange_reply())
    token, source = copilot.resolve_api_key_secret()
    assert token.startswith("tid=acct") and source == "GH_TOKEN"


def test_resolve_api_key_secret_defers_to_the_pool_without_any_token(copilot):
    """None lets Eva's generic ladder serve a pooled `eva auth add copilot --api-key` row."""
    assert copilot.resolve_api_key_secret() is None


def test_resolve_api_key_secret_refuses_an_unsupported_env_token(make_profiles):
    copilot, _ = make_profiles({"GITHUB_TOKEN": GH_CLASSIC})
    assert copilot.resolve_api_key_secret() == ("", "")


def test_runtime_base_url_follows_the_exchange(make_profiles, http):
    """The exchange's endpoint is authoritative for Enterprise / proxied accounts."""
    copilot, _ = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER})
    http(_exchange_reply())
    assert copilot.runtime_base_url(api_key="tid", default="https://api.githubcopilot.com", env_url="") == (
        "https://api.enterprise.githubcopilot.com")
    assert copilot.runtime_base_url(api_key="tid", default="https://api.githubcopilot.com",
                                    env_url="https://configured.example") == "https://api.enterprise.githubcopilot.com"


def test_runtime_base_url_without_a_token_uses_env_then_default(copilot):
    assert copilot.runtime_base_url(api_key="", default="https://api.githubcopilot.com", env_url="") == (
        "https://api.githubcopilot.com")
    assert copilot.runtime_base_url(api_key="", default="https://api.githubcopilot.com",
                                    env_url="https://configured.example/") == "https://configured.example"


def test_prepare_pool_entry_exchanges_a_raw_pooled_token(make_profiles, http):
    copilot, _ = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER})

    class Entry:
        access_token = GH_USER
        base_url = "https://api.githubcopilot.com"

    http(_exchange_reply())
    entry = Entry()
    assert copilot.prepare_pool_entry(entry, GH_USER).startswith("tid=acct")
    assert entry.access_token.startswith("tid=acct")
    assert entry.base_url == "https://api.enterprise.githubcopilot.com"


def test_prepare_pool_entry_leaves_an_exchanged_token_alone(copilot):
    class Entry:
        access_token = "tid=already"
        base_url = "https://api.githubcopilot.com"

    entry = Entry()
    assert copilot.prepare_pool_entry(entry, "tid=already") == "tid=already"
    assert entry.access_token == "tid=already"


def test_seed_pool_credentials_seeds_a_raw_ambient_token_without_a_request(make_profiles):
    """GH_TOKEN alone is not a choice of Copilot: seed the raw token, no exchange yet."""
    copilot, _ = make_profiles({"GH_TOKEN": GH_OAUTH})
    rows = copilot.seed_pool_credentials(suppressed_sources=frozenset(), explicitly_configured=False)
    assert rows == [{"source": "env:GH_TOKEN", "access_token": GH_OAUTH, "base_url": None, "label": "GH_TOKEN"}]


def test_seed_pool_credentials_exchanges_copilot_github_token(make_profiles, http):
    copilot, _ = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER})
    calls = http(_exchange_reply())
    rows = copilot.seed_pool_credentials(suppressed_sources=frozenset(), explicitly_configured=True)
    assert rows[0]["access_token"].startswith("tid=acct")
    assert rows[0]["base_url"] == "https://api.enterprise.githubcopilot.com"
    assert len(calls) == 1


def test_seed_pool_credentials_honours_suppressed_sources(make_profiles):
    copilot, _ = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER, "GH_TOKEN": GH_OAUTH})
    assert copilot.seed_pool_credentials(
        suppressed_sources=frozenset({"env:COPILOT_GITHUB_TOKEN", "env:GH_TOKEN", "env:GITHUB_TOKEN"}),
        explicitly_configured=True) == []
    assert copilot.seed_pool_credentials(
        suppressed_sources=frozenset({"env:COPILOT_GITHUB_TOKEN"}), explicitly_configured=True) == []


def test_remove_credential_source_suppresses_every_env_variant(copilot):
    sources, hints = copilot.remove_credential_source("env:GH_TOKEN")
    assert set(sources) == {"env:COPILOT_GITHUB_TOKEN", "env:GH_TOKEN", "env:GITHUB_TOKEN"}
    assert any("shell environment is unchanged" in hint for hint in hints)
    assert copilot.remove_credential_source("manual:device_code") is None


@pytest.mark.parametrize("reason", ["unauthorized", "stale", "auxiliary_unauthorized"])
def test_refresh_runtime_credentials_re_exchanges(reason, make_profiles, http):
    copilot, _ = make_profiles({"COPILOT_GITHUB_TOKEN": GH_USER})
    fresh = _exchange_reply(token="tid=fresh;proxy-ep=proxy.enterprise.githubcopilot.com")
    calls = http(fresh, fresh)
    token, base_url = copilot.refresh_runtime_credentials(reason=reason)
    assert token.startswith("tid=fresh")
    assert base_url == "https://api.enterprise.githubcopilot.com"
    assert len(calls) == 1


def test_refresh_runtime_credentials_without_a_token_returns_none(copilot):
    assert copilot.refresh_runtime_credentials(reason="unauthorized") is None
    assert copilot.refresh_runtime_credentials(reason="unknown-reason") is None


def test_credential_refresh_notices(copilot):
    assert copilot.credential_refresh_notice(reason="stale").startswith("Copilot credential re-exchanged")
    assert copilot.credential_refresh_notice(reason="unauthorized").startswith("Copilot credentials refreshed")
    assert copilot.credential_refresh_notice(reason="other") == ""


@pytest.mark.parametrize("status, message, stale", [
    (403, "forbidden", True),
    (403, "permission denied", True),
    (400, "Error code: 400 - model_not_available_for_integrator", True),
    (400, "The requested model is not supported", True),
    (400, "Error code: 400 - model_not_supported", True),
    (500, "forbidden", False),
    (401, "IDE token expired", False),
])
def test_stale_credential_classification(status, message, stale, copilot):
    assert copilot.is_stale_credential_error(status_code=status, message=message) is stale


def test_connection_bound_replay_401_is_not_a_stale_credential_error(copilot):
    message = "Input item does not belong to this connection"
    assert copilot.is_stale_credential_error(status_code=401, message=message) is False


def test_missing_credentials_hint_names_the_supported_token_types(copilot):
    hint = copilot.missing_credentials_hint()
    assert "COPILOT_GITHUB_TOKEN" in hint
    assert "github_pat_" in hint and "ghp_*" in hint
    assert "eva auth add copilot --api-key" in hint


def test_github_models_free_tier_413_gets_the_hint(copilot):
    hint = copilot.request_rejection_hint(status_code=413, base_url="https://models.inference.ai.azure.com")
    assert hint and any("~8K tokens" in line for line in hint)
    assert copilot.request_rejection_hint(status_code=413, base_url="https://api.githubcopilot.com") == ()
    assert copilot.request_rejection_hint(status_code=400, base_url="https://models.inference.ai.azure.com") == ()


def test_validate_setup_api_key_rejects_a_classic_pat(copilot, capsys):
    assert copilot.validate_setup_api_key(GH_CLASSIC) is False
    assert "ghp_*" in capsys.readouterr().out
    assert copilot.validate_setup_api_key(GH_USER) is True


class _Secrets:
    def __init__(self, values):
        self._values = values

    def get(self, name):
        return self._values.get(name)

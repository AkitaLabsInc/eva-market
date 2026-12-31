"""The plugin as Eva loads it: both provider profiles, their stable ids, and the ACP transport."""

from __future__ import annotations

import importlib

import pytest

from hermes_sdk.models import AcpOptions, ExternalProcess, ModelProvider
from hermes_sdk.providers import ProviderProfile


def test_plugin_declares_two_model_provider_factories(pkg):
    assert pkg.PROVIDER_NAMES == ("copilot", "copilot-acp")
    assert len(pkg.plugin.model_factories) == 2


def test_profiles_keep_stable_ids_aliases_and_env(pkg, profiles, mods):
    copilot, acp = profiles
    assert isinstance(copilot, ProviderProfile) and isinstance(acp, ProviderProfile)
    assert copilot.name == "copilot"
    assert copilot.aliases == ("github-copilot", "github-models", "github-model", "github")
    assert copilot.display_name == "GitHub Copilot"
    assert copilot.base_url == "https://api.githubcopilot.com"
    assert copilot.env_vars == ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN")
    # api_key keeps Eva's generic `eva model` / `eva auth` flow for the profile's registry row.
    assert copilot.auth_type == "api_key"
    assert copilot.registry_auth_type == "api_key"
    assert copilot.base_url_env_var == "COPILOT_API_BASE_URL"
    assert copilot.registry_after == "lmstudio"
    assert copilot.hostnames == ("githubcopilot.com", "models.github.ai")
    assert copilot.models_dev_id == "github-copilot"
    assert copilot.aggregator is True and copilot.catalog_aliases is True
    assert copilot.fallback_models == ()
    assert copilot.static_models == mods("copilot.catalog").STATIC_MODELS

    assert acp.name == "copilot-acp"
    assert acp.aliases == ("github-copilot-acp", "copilot-acp-agent")
    assert acp.display_name == "GitHub Copilot ACP"
    assert acp.base_url == "acp://copilot"
    assert acp.auth_type == "external_process"
    assert acp.env_vars == ()
    assert acp.static_models == ("copilot-acp",)


def test_responses_route_fields_are_set(copilot):
    assert copilot.responses_issuer_kind == "github_responses"
    assert copilot.responses_replay_item_ids is False
    assert copilot.responses_prompt_cache_key is False
    assert copilot.responses_trusts_completed_status is False
    assert copilot.responses_native_compaction is False
    assert copilot.responses_profile_reasoning is True
    assert copilot.message_carrier_opaque == "reasoning_opaque"
    assert copilot.message_carrier_text == "reasoning_text"
    assert copilot.replays_tool_call_signatures is True


def test_acp_profile_wraps_an_external_process_acp_transport(pkg, acp):
    acp_mod = importlib.import_module("eva_github_copilot_plugin.copilot_acp")
    transport = acp_mod.ACP_TRANSPORT
    assert isinstance(transport, ExternalProcess)
    assert isinstance(transport.acp, AcpOptions)
    # The built-in ACP client is the transport: no custom client (hosted profiles cannot carry one).
    assert acp.use_builtin_acp is True
    assert acp.acp_options == transport.acp
    assert acp.process_command == "copilot"
    assert acp.process_args == ("--acp", "--stdio")
    assert acp.process_command_env_vars == ("HERMES_COPILOT_ACP_COMMAND", "COPILOT_CLI_PATH")
    assert acp.process_args_env_var == "HERMES_COPILOT_ACP_ARGS"
    # No REST models endpoint and no HTTP health probe on the acp:// marker.
    assert acp.supports_model_listing is False
    assert acp.supports_health_check is False


def test_acp_keep_env_only_names_declared_secrets(acp, declared_env):
    assert acp.acp_keep_env == ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN")
    assert set(acp.acp_keep_env) <= declared_env


def test_both_profiles_use_the_base_client_builder(profiles):
    """A plugin-hosted profile may not override ``create_client`` (it would return a live client)."""
    for profile in profiles:
        assert type(profile).create_client is ProviderProfile.create_client


def test_profiles_are_provider_profiles_not_model_declarations(profiles):
    for profile in profiles:
        assert not isinstance(profile, ModelProvider)


def test_factory_construction_reads_no_secret(pkg, tmp_path, host_cls):
    from hermes_sdk import ModelServices

    class Boom:
        def get(self, name):
            raise AssertionError(f"factory read secret {name} during activation")

    services = ModelServices(lambda: tmp_path, Boom(), "1.1.0", host_cls(tmp_path))
    built = [factory(services) for factory in pkg.plugin.model_factories]
    assert [p.name for p in built] == ["copilot", "copilot-acp"]


def test_secret_reader_only_asks_for_names_declared_in_the_manifest(pkg, tmp_path, declared_env, host_cls):
    from hermes_sdk import ModelServices

    reads: list[str] = []

    class Recording:
        def __init__(self, values):
            self.values = values

        def get(self, name):
            reads.append(name)
            return self.values.get(name)

    services = ModelServices(lambda: tmp_path, Recording({"GH_TOKEN": "ghu_" + "a" * 36}), "1.1.0", host_cls(tmp_path))
    copilot, acp = [factory(services) for factory in pkg.plugin.model_factories]

    copilot.account_status()
    acp.external_auth_evidence()
    acp.account_status()
    copilot.missing_credentials_hint()
    copilot.request_rejection_hint(status_code=413, base_url="https://models.inference.ai.azure.com")
    # No COPILOT_GITHUB_TOKEN: the picker gate declines before any catalog work.
    assert copilot.picker_catalog() is None
    assert acp.picker_catalog() is None

    assert reads and set(reads) <= declared_env


@pytest.mark.parametrize("var", ["COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"])
def test_account_status_reads_the_env_token(var, make_profiles):
    copilot, acp = make_profiles({var: "gho_" + "b" * 36})
    status = copilot.account_status()
    assert status["logged_in"] is True
    assert status["source"] == "env_var"
    assert status["source_label"] == var
    assert acp.external_auth_evidence() == (True, f"env: {var}")


def test_account_status_without_a_token(copilot, acp):
    assert copilot.account_status() == {"logged_in": False, "source": None}
    assert acp.external_auth_evidence() == (False, None)


def test_account_status_ignores_a_rejected_classic_pat(make_profiles):
    copilot, _acp = make_profiles({"GITHUB_TOKEN": "ghp_" + "c" * 36})
    assert copilot.account_status()["logged_in"] is False

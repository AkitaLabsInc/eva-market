"""pass-secrets — pass (password-store) secret source and /secret command for Eva.

One plugin, two capabilities sharing only the store on disk:

``.source``
    The read half: a ``SecretSource`` registered through ``plugin.provider``.
    Eva's secret-source orchestrator calls ``fetch()`` at startup when
    ``secrets.pass`` is enabled, and applies the returned ``{ENV_VAR: value}``
    with its normal precedence/provenance rules. Nothing here sees chat traffic.

``.chat``
    The write half: the ``/secret`` slash command stores a new entry via
    ``pass insert -m -f`` with the value on stdin. It consumes the command's
    arguments before any agent turn and never echoes the value.

Config in the profile's ``config.yaml``::

    secrets:
      sources: [pass]
      pass:
        enabled: true
        store_path: ~/.password-store
        subdirs: [shared, work]
    plugins:
      entries:
        pass-secrets:
          settings:
            store_path: ~/.password-store   # /secret writes here; keep equal to secrets.pass.store_path
"""

from __future__ import annotations

from typing import Any

from hermes_sdk import CommandContext, HookContext, ModelOutput, Plugin, model
from hermes_sdk.providers import SecretSource

from . import chat as _chat
from . import source as _source

plugin = Plugin()


def _make_source(services: Any) -> SecretSource:
    """Provider factory: hand the source this activation's Services for audit.log."""
    return _source.PassSource(services)


# Read half: one SecretSource instance per activation. The factory keeps the
# plugin's data_dir reachable from fetch() (where the audit line is written).
plugin.provider(_make_source)

# A prompt note that appears only for a profile where pass actually fetched.
plugin.system_prompt_section(
    "pass-secrets-resolution", _source.prompt_section, max_chars=1600
)


@plugin.command(
    "secret",
    "Store a secret in the pass store; never echoed back or sent to the model.",
    args_hint="<shared|agent>/<NAME> <value>",
    argument_mode="text",
)
def secret_command(ctx: CommandContext, raw_args: str) -> str:
    return _chat.handle_secret(raw_args, ctx.services)


@plugin.on(model.output, hold_stream=True)
def redact_resolved_secrets(ctx: HookContext, event: ModelOutput) -> str | None:
    """Scrub fetched pass values (and Eva-recognized secrets) from replies."""
    return _source.redact_model_output(event.response_text, ctx.services)

"""pass-secrets: a password-store secret source plus a /secret command.

Two halves share only the store on disk:

* ``vault.PasswordStoreSource`` -- registered through ``plugin.provider``.
  Eva's secret-source orchestrator calls its ``fetch()`` at startup when
  ``secrets.pass`` is enabled and applies the returned mapping with its
  usual precedence and provenance rules. This half never sees chat text.
* the ``/secret`` slash command in ``slash`` -- stores a new entry with
  ``pass insert``, value on stdin, before any agent turn starts.

Profile configuration (``config.yaml``)::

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
            store_path: ~/.password-store   # /secret writes here
"""

from __future__ import annotations

from typing import Any

from hermes_sdk import CommandContext, HookContext, ModelOutput, Plugin, model
from hermes_sdk.providers import SecretSource

from . import slash, vault

plugin = Plugin()


def _build_source(services: Any) -> SecretSource:
    """Provider factory: give the source this activation's services.

    Holding onto services is what lets ``fetch()`` write its audit line
    into the plugin data directory instead of guessing a path.
    """
    return vault.PasswordStoreSource(services)


plugin.provider(_build_source)

# Shown only in sessions of a profile whose pass source actually ran.
plugin.system_prompt_section(
    "pass-secrets-resolution", vault.render_prompt_note, max_chars=1600
)


@plugin.command(
    "secret",
    "Store a secret in the pass store; the value is never echoed back "
    "or sent to the model.",
    args_hint="<shared|agent>/<NAME> <value>",
    argument_mode="text",
)
def _secret_command(ctx: CommandContext, raw_args: str) -> str:
    return slash.run_secret_command(raw_args, ctx.services)


@plugin.on(model.output, hold_stream=True)
def _scrub_reply(ctx: HookContext, event: ModelOutput) -> str | None:
    """Keep fetched pass values out of model replies."""
    return vault.scrub_model_reply(event.response_text, ctx.services)

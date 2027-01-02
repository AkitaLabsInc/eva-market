"""Adapters between the SDK tool surface and the agenda core.

Handlers return plain dicts on success and ``ToolError`` values on expected
failures. A helper that blows up unexpectedly — including one that raises
``SystemExit`` — becomes a tool error rather than a dead agent, while a real
``KeyboardInterrupt`` is left alone to propagate.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from hermes_sdk import Services, ToolError

from .agenda import NeedsSignIn, load_agenda, write_state

logger = logging.getLogger(__name__)

SIGN_IN_HINT = "eva auth add calendar-agenda:google"


def today(services: Services) -> object:
    """Agenda payload for ``calendar_agenda_list_today``."""
    try:
        return load_agenda(services=services)
    except NeedsSignIn as exc:
        return ToolError(str(exc), {"reason": "sign_in_required"})
    except (Exception, SystemExit) as exc:
        logger.error("calendar_agenda_list_today failed (%s)", type(exc).__name__)
        return ToolError(
            f"Could not read Google Calendar ({type(exc).__name__}). "
            f"If this profile has never signed in, run `{SIGN_IN_HINT}`."
        )


def record_state(services: Services, args: Mapping[str, Any]) -> object:
    """Verified update result for ``calendar_agenda_set_state``."""
    try:
        return write_state(
            event_id=args.get("event_id", ""),
            outcome=args.get("outcome", ""),
            keep_slot=args.get("keep_slot"),
            actual_end=args.get("actual_end"),
            services=services,
        )
    except NeedsSignIn as exc:
        return ToolError(str(exc), {"reason": "sign_in_required"})
    except ValueError as exc:
        return ToolError(str(exc))
    except (Exception, SystemExit) as exc:
        logger.error("calendar_agenda_set_state failed (%s)", type(exc).__name__)
        return ToolError(
            f"Calendar state update failed ({type(exc).__name__}); "
            "no successful update is being claimed."
        )

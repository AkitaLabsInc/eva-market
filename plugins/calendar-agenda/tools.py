"""Tool handlers for reading today's agenda and updating its private state.

The SDK declarations live in ``__init__.py``; these handlers turn the profile's
services into a dict result or a ``ToolError``. Expected failures (bad arguments,
cancelled events, a missing sign-in) and unexpected helper failures (including a
helper that raises ``SystemExit``) become ``ToolError``; ``KeyboardInterrupt``
stays a real interrupt.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from hermes_sdk import Services, ToolError

from .calendar_agenda_service import ProviderSignedOut, list_today_events, set_event_state

logger = logging.getLogger(__name__)
TOOLSET = "calendar_agenda"
SIGN_IN_HINT = "eva auth add calendar-agenda:google"


def _handle_list_today(services: Services) -> object:
    try:
        return list_today_events(services=services)
    except ProviderSignedOut as exc:
        return ToolError(str(exc), {"reason": "sign_in_required"})
    except (Exception, SystemExit) as exc:
        logger.error("calendar_agenda_list_today failed (%s)", type(exc).__name__)
        return ToolError(
            f"Could not read Google Calendar ({type(exc).__name__}). "
            f"If this profile has never signed in, run `{SIGN_IN_HINT}`."
        )


def _handle_set_state(services: Services, args: Mapping[str, Any]) -> object:
    try:
        result = set_event_state(
            event_id=args.get("event_id", ""),
            outcome=args.get("outcome", ""),
            keep_slot=args.get("keep_slot"),
            actual_end=args.get("actual_end"),
            services=services,
        )
        return result
    except ProviderSignedOut as exc:
        return ToolError(str(exc), {"reason": "sign_in_required"})
    except ValueError as exc:
        return ToolError(str(exc))
    except (Exception, SystemExit) as exc:
        logger.error("calendar_agenda_set_state failed (%s)", type(exc).__name__)
        return ToolError(
            f"Calendar state update failed ({type(exc).__name__}); no successful update is being claimed."
        )

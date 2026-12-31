"""copilot-acp picker catalog: the signed-in CLI session's models, else the HTTP ``copilot``
provider's catalog (same account id space).

The session probe used the CLI client this plugin no longer ships: Eva's built-in ACP client is
the transport now (``ExternalProcess(acp=AcpOptions(...))``), and it is the host that opens the
session, so this module cannot list a live session's models without spawning the CLI itself.
What remains is the shared account catalog of the HTTP ``copilot`` provider, gated so a home that
never chose Copilot keeps the curated/placeholder list.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)


def acp_picker_catalog(force_refresh: bool = False, *, secrets: Any = None) -> Optional[list[str]]:
    """The account's Copilot catalog ids, else None (Eva then serves the profile's static list)."""
    from ..copilot.catalog import copilot_picker_catalog

    try:
        return copilot_picker_catalog(force_refresh, secrets=secrets)
    except Exception:
        logger.debug("copilot-acp catalog lookup failed", exc_info=True)
        return None

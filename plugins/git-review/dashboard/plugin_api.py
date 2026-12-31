"""Dashboard/Desktop backend routes for git-review.

Eva mounts this file as the plugin's backend API at ``/api/plugins/git-review``.
``dashboard_backend`` builds the router with the serving profile's SDK
``Services`` for each request, so the routes use the same settings, data
directory and profile workspace as the plugin's ``git_review_select`` tool.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path

_PACKAGE = Path(__file__).resolve().parents[1] / "git_review"
_NAME = "_git_review_http"

# Load the plugin's own package fresh on every mount (a remount after an update
# must not reuse a previously loaded copy).
for _key in [key for key in sys.modules if key == _NAME or key.startswith(_NAME + ".")]:
    del sys.modules[_key]

_spec = importlib.util.spec_from_file_location(
    _NAME, _PACKAGE / "__init__.py", submodule_search_locations=[str(_PACKAGE)]
)
if _spec is None or _spec.loader is None:
    raise ImportError("cannot load the git_review package")
_module = importlib.util.module_from_spec(_spec)
sys.modules[_NAME] = _module
_spec.loader.exec_module(_module)
api = importlib.import_module(_NAME + ".api")


class _DashboardBackend:
    """``hermes_sdk.services.DashboardBackend``: the router reads Services per request."""

    def build_router(self, services):
        return api.build_router(lambda: services.services)


dashboard_backend = _DashboardBackend()

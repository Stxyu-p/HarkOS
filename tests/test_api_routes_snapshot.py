"""Route-parity snapshot for hark_api (Task 5 Step 1).

Pins the exact (method, path) surface of ``hark_api.router`` so a route
dropped, renamed, or re-m chaos-ed during the APIRouter -> stdlib Router
migration fails loudly. ONE enumeration helper walks both shapes:

- ``hark.http.Router`` (the migrated state): ``route.method`` /
  ``route.path`` from ``Router.routes``.
- a legacy FastAPI ``APIRouter`` (the pre-migration baseline this file was
  checked against): ``route.methods`` x ``route.path`` from
  ``APIRouter.routes``.

Run against the OLD interface once to freeze ``EXPECTED_ROUTES`` below;
the same helper then validates the NEW Router without edits.
"""

from __future__ import annotations

import pytest

import hark_api

PREFIX = "/api/plugins/hark"

# Frozen (method, path) pairs — 70 routes as of the Task 5 migration
# baseline (f7e3ff5). Sorted so diffs are readable; the test sorts both
# sides anyway.
EXPECTED_ROUTES = [
    ("DELETE", "/dictate/dictionary/{spoken}"),
    ("DELETE", "/forge/{item_id}"),
    ("DELETE", "/mcp/{name}"),
    ("DELETE", "/persona/{name}"),
    ("DELETE", "/privacy/activity"),
    ("DELETE", "/setup/credentials"),
    ("GET", "/agents"),
    ("GET", "/ambient"),
    ("GET", "/approvals"),
    ("GET", "/dictate/dictionary"),
    ("GET", "/dictate/history"),
    ("GET", "/dictate/status"),
    ("GET", "/evolution"),
    ("GET", "/forge"),
    ("GET", "/forge/{item_id}"),
    ("GET", "/hotkeys"),
    ("GET", "/journal"),
    ("GET", "/look"),
    ("GET", "/log"),
    ("GET", "/mcp"),
    ("GET", "/mcp/{name}/auth"),
    ("GET", "/memory"),
    ("GET", "/memory/inventory"),
    ("GET", "/missions"),
    ("GET", "/models"),
    ("GET", "/models/registry"),
    ("GET", "/privacy/data"),
    ("GET", "/privacy/export"),
    ("GET", "/progress"),
    ("GET", "/settings/export"),
    ("GET", "/setup/status"),
    ("GET", "/status"),
    ("GET", "/stream"),
    ("GET", "/telemetry"),
    ("GET", "/trinity"),
    ("POST", "/approvals/answer"),
    ("POST", "/approvals/scopes/clear"),
    ("POST", "/approvals/{approval_id}/proof"),
    ("POST", "/brain/test"),
    ("POST", "/dictate/dictionary"),
    ("POST", "/dictate/toggle"),
    ("POST", "/dictate/transcribe"),
    ("POST", "/edit/answer"),
    ("POST", "/edit/proof"),
    ("POST", "/evolution/promote/{fingerprint}"),
    ("POST", "/evolution/rollback/{entry_id}"),
    ("POST", "/forge/create"),
    ("POST", "/forge/run"),
    ("POST", "/forge/watch"),
    ("POST", "/forge/{item_id}/rollback"),
    ("POST", "/hotkeys"),
    ("POST", "/journal/note"),
    ("POST", "/log"),
    ("POST", "/mcp"),
    ("POST", "/mcp/{name}/authorize"),
    ("POST", "/mcp/{name}/enable"),
    ("POST", "/mcp/{name}/revoke"),
    ("POST", "/missions"),
    ("POST", "/missions/{mission_id}/cancel"),
    ("POST", "/missions/{mission_id}/rollback"),
    ("POST", "/missions/{mission_id}/steer"),
    ("POST", "/orb/drop"),
    ("POST", "/orb/overlay/toggle"),
    ("POST", "/orb/point_ask"),
    ("POST", "/persona"),
    ("POST", "/session"),
    ("POST", "/settings"),
    ("POST", "/settings/import"),
    ("POST", "/setup/credentials"),
    ("POST", "/telemetry"),
    ("POST", "/tool"),
]


def enumerate_routes(router) -> list[tuple[str, str]]:
    """(method, path) pairs for both Router shapes, sorted."""
    pairs: list[tuple[str, str]] = []
    for route in router.routes:
        if isinstance(route, tuple):
            # stdlib hark.http.Router: (method, path, handler) triples.
            pairs.append((route[0], route[1]))
            continue
        methods = getattr(route, "methods", None)
        if methods:
            for method in methods:
                pairs.append((method, route.path))
        else:
            pairs.append((route.method, route.path))
    return sorted(pairs)


def test_hark_api_route_surface_is_pinned():
    actual = enumerate_routes(hark_api.router)
    assert actual == sorted(EXPECTED_ROUTES), (
        "\nhark_api route surface changed:\n"
        f"  dropped: {sorted(set(EXPECTED_ROUTES) - set(actual))}\n"
        f"  added:   {sorted(set(actual) - set(EXPECTED_ROUTES))}\n"
        "If this is an intentional route change, update EXPECTED_ROUTES "
        "in tests/test_api_routes_snapshot.py in the same commit."
    )
    assert len(actual) == 71


@pytest.mark.parametrize("method,path", EXPECTED_ROUTES)
def test_each_pinned_route_is_registered(method, path):
    assert (method, path) in set(enumerate_routes(hark_api.router))

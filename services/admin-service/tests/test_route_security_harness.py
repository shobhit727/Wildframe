"""Route harness for admin-service: authn, authz (role), error shape, rate limit.

The checks live in ``wildframe_auth.testing``; this file only states the service policy.
"""

import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.append(str(Path(__file__).resolve().parents[3]))
from scripts.readiness import matrix  # noqa: E402

import app.api.routes.admin as admin_routes  # noqa: E402
from app.core.database import get_db  # noqa: E402
from app.core.settings import settings  # noqa: E402
from app.main import app  # noqa: E402
from wildframe_auth.testing.routes import Policy, RouteHarness, null_db  # noqa: E402
from wildframe_auth.testing.suite import install_suite  # noqa: E402

SERVICE = "admin-service"

# covers: admin-service | * | authn
# covers: admin-service | GET /api/v1/admin/alerts | authz
# covers: admin-service | GET /api/v1/admin/alerts/critical | authz
# covers: admin-service | GET /api/v1/admin/audit | authz
# covers: admin-service | GET /api/v1/admin/audit/admin/{admin_id} | authz
# covers: admin-service | GET /api/v1/admin/audit/resource/{resource_type}/{resource_id} | authz
# covers: admin-service | GET /api/v1/admin/config | authz
# covers: admin-service | GET /api/v1/admin/config/{key} | authz
# covers: admin-service | GET /api/v1/admin/content/flagged | authz
# covers: admin-service | GET /api/v1/admin/stats | authz
# covers: admin-service | GET /api/v1/admin/users/moderated | authz
# covers: admin-service | GET /api/v1/admin/users/moderation/{user_id} | authz
# covers: admin-service | POST /api/v1/admin/alerts | authz
# covers: admin-service | POST /api/v1/admin/alerts/{alert_id}/acknowledge | authz
# covers: admin-service | POST /api/v1/admin/config | authz
# covers: admin-service | POST /api/v1/admin/content/flag | authz
# covers: admin-service | POST /api/v1/admin/content/resolve | authz
# covers: admin-service | POST /api/v1/admin/users/moderate | authz
# covers: admin-service | * | ratelimit

STEP_UP = {"POST /api/v1/admin/users/moderate", "POST /api/v1/admin/content/resolve"}


@contextmanager
def _valid_ctx():
    # the access-token auth-version round trip to auth-service is the only extra
    with patch.object(admin_routes, "_enforce_auth_version", AsyncMock(return_value=None)):
        yield


def _step_up(h, route):
    if route.key not in STEP_UP:
        return {}
    extra = {"scope": "admin:destructive", "amr": ["pwd"]}
    return {"X-Admin-Reauth": h.mint(role="admin", typ="admin_step_up", extra=extra)}


def _build() -> RouteHarness:
    routes = matrix.service_routes(SERVICE)[0]
    admin = {f"{m} {p}": "admin" for m, p in routes if p.startswith("/api/v1/admin/")}
    policy = Policy(
        service=SERVICE,
        audience=settings.JWT_AUDIENCE,
        issuer=settings.JWT_ISSUER,
        public={
            "GET /health": "liveness probe, status-only body",
            "GET /ready": "readiness probe for the orchestrator, no data",
        },
        metrics_routes=("GET /metrics",),
        roles=admin,
        overrides={get_db: null_db},
        valid_ctx=_valid_ctx,
        control_headers=_step_up,
        service_dir=Path(__file__).resolve().parents[1],
    )
    return RouteHarness(app, policy, routes, settings)


HARNESS = install_suite(globals(), _build)

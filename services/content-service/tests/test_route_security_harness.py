"""Route harness for content-service: authn, authz (role), error shape, rate limit.

The checks live in ``wildframe_auth.testing``; this file only states the service policy.
"""

import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.append(str(Path(__file__).resolve().parents[3]))
from scripts.readiness import matrix  # noqa: E402

import app.api.routes as content_routes  # noqa: E402
from app.core.database import db_manager  # noqa: E402
from app.core.settings import settings  # noqa: E402
from app.main import app  # noqa: E402
from wildframe_auth.testing.routes import Policy, RouteHarness, null_db  # noqa: E402
from wildframe_auth.testing.suite import install_suite  # noqa: E402

SERVICE = "content-service"

# covers: content-service | * | authn
# covers: content-service | DELETE /api/v1/content/{content_id} | authz
# covers: content-service | DELETE /api/v1/content/{content_id}/seasons/{season_id} | authz
# covers: content-service | DELETE /api/v1/content/{content_id}/seasons/{season_id}/episodes/{episode_id} | authz
# covers: content-service | DELETE /api/v1/genres/{genre_id} | authz
# covers: content-service | POST /api/v1/content | authz
# covers: content-service | POST /api/v1/content/{content_id}/cast | authz
# covers: content-service | POST /api/v1/content/{content_id}/publish | authz
# covers: content-service | POST /api/v1/content/{content_id}/recommendations | authz
# covers: content-service | POST /api/v1/content/{content_id}/seasons | authz
# covers: content-service | POST /api/v1/content/{content_id}/seasons/{season_id}/episodes | authz
# covers: content-service | POST /api/v1/genres | authz
# covers: content-service | POST /api/v1/reindex | authz
# covers: content-service | PUT /api/v1/content/{content_id} | authz
# covers: content-service | PUT /api/v1/content/{content_id}/seasons/{season_id} | authz
# covers: content-service | PUT /api/v1/content/{content_id}/seasons/{season_id}/episodes/{episode_id} | authz
# covers: content-service | PUT /api/v1/genres/{genre_id} | authz
# covers: content-service | * | ratelimit

CATALOG = "public catalog read: published metadata only, no user data"


@contextmanager
def _valid_ctx():
    with patch.object(content_routes, "_enforce_auth_version", AsyncMock(return_value=None)):
        yield


def _build() -> RouteHarness:
    routes = matrix.service_routes(SERVICE)[0]
    public, roles, scoped = {}, {}, {}
    for m, p in routes:
        k = f"{m} {p}"
        if p == "/metrics":
            continue
        if p in ("/", "/health", "/ready"):
            public[k] = "liveness/readiness/root probe, no data"
        elif m == "GET":
            public[k] = CATALOG
        elif m == "POST" and p.endswith("/ratings"):
            scoped[k] = "rating is attributed to the token subject; no foreign owner id"
        else:
            roles[k] = "admin"
    policy = Policy(
        service=SERVICE,
        audience=settings.JWT_AUDIENCE,
        issuer=settings.JWT_ISSUER,
        public=public,
        metrics_routes=("GET /metrics",),
        roles=roles,
        caller_scoped=scoped,
        overrides={db_manager.get_session: null_db},
        valid_ctx=_valid_ctx,
        service_dir=Path(__file__).resolve().parents[1],
    )
    return RouteHarness(app, policy, routes, settings)


HARNESS = install_suite(globals(), _build)

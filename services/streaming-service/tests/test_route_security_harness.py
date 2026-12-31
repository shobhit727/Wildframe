"""Route harness for streaming-service: authn, authz/IDOR, error shape, rate limit.

The checks live in ``wildframe_auth.testing``; this file only states the service policy.
"""

import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.append(str(Path(__file__).resolve().parents[3]))
from scripts.readiness import matrix  # noqa: E402

import app.api.routes as stream_routes  # noqa: E402
from app.core.database import db_manager  # noqa: E402
from app.core.settings import settings  # noqa: E402
from app.main import app  # noqa: E402
from wildframe_auth.testing.routes import Policy, RouteHarness, null_db  # noqa: E402
from wildframe_auth.testing.suite import install_suite  # noqa: E402

SERVICE = "streaming-service"
P = "/api/v1"

# covers: streaming-service | * | authn
# covers: streaming-service | GET /api/v1/users/{user_id}/downloads | authz
# covers: streaming-service | GET /api/v1/users/{user_id}/playback-sessions | authz
# covers: streaming-service | PATCH /api/v1/transcoding-jobs/{job_id}/progress | authz
# covers: streaming-service | POST /api/v1/cdn-regions | authz
# covers: streaming-service | POST /api/v1/manifests | authz
# covers: streaming-service | POST /api/v1/quality-profiles | authz
# covers: streaming-service | POST /api/v1/transcoding-jobs | authz
# covers: streaming-service | * | ratelimit

PUBLIC = {
    "GET /health": "liveness probe, status-only body",
    "GET /ready": "readiness probe for the orchestrator, no data",
    f"GET {P}/episodes/{{episode_id}}/manifest": "signed-URL path: the signature is the credential",
    f"GET {P}/quality-profiles": "public catalog of encoding ladders, no user data",
    f"GET {P}/quality-profiles/{{profile_id}}": "public catalog of encoding ladders, no user data",
    f"GET {P}/cdn-regions": "public CDN region list used by players",
    f"GET {P}/cdn-regions/{{region_id}}": "public CDN region record",
}
# Anonymous operational reads: real bug, tracked in #1305 (fix PR open). These are NOT
# allowlisted as public; the authn check for them is a strict xfail that flips when fixed.
KNOWN = {
    f"authn:GET {P}/transcoding-jobs/pending": "#1305",
    f"authn:GET {P}/transcoding-jobs/{{job_id}}": "#1305",
}
RESOURCE = "ownership is compared in the handler against the stored session/download/manifest row"
ADMIN = {
    f"POST {P}/manifests",
    f"POST {P}/transcoding-jobs",
    f"PATCH {P}/transcoding-jobs/{{job_id}}/progress",
    f"POST {P}/quality-profiles",
    f"POST {P}/cdn-regions",
}


@contextmanager
def _valid_ctx():
    with patch.object(stream_routes, "_enforce_auth_version", AsyncMock(return_value=None)):
        yield


def _build() -> RouteHarness:
    routes = matrix.service_routes(SERVICE)[0]
    keys = {f"{m} {p}" for m, p in routes}
    resource = {
        k: RESOURCE
        for k in keys
        if k not in PUBLIC
        and k not in ADMIN
        and "{user_id}" not in k
        and k != "GET /metrics"
        and not k.startswith(f"GET {P}/transcoding-jobs")
    }
    # Anonymous transcoding reads (#1305): classify as role-gated (what they should be).
    admin = {k: "admin" for k in ADMIN} | {
        f"GET {P}/transcoding-jobs/pending": "admin",
        f"GET {P}/transcoding-jobs/{{job_id}}": "admin",
    }
    policy = Policy(
        service=SERVICE,
        audience=settings.JWT_AUDIENCE,
        issuer=settings.JWT_ISSUER,
        public=PUBLIC,
        metrics_routes=("GET /metrics",),
        roles=admin,
        resource_owned=resource,
        known_failures=KNOWN | {k.replace("authn:", "authz:"): v for k, v in KNOWN.items()},
        overrides={db_manager.get_session: null_db},
        valid_ctx=_valid_ctx,
        service_dir=Path(__file__).resolve().parents[1],
    )
    return RouteHarness(app, policy, routes, settings)


HARNESS = install_suite(globals(), _build)

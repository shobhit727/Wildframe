"""Route harness for recommendation-service: authn, authz/IDOR, error shape, rate limit.

The checks live in ``wildframe_auth.testing``; this file only states the service policy.
"""

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[3]))
from scripts.readiness import matrix  # noqa: E402

from app.core.database import get_db  # noqa: E402
from app.core.settings import settings  # noqa: E402
from app.main import app  # noqa: E402
from wildframe_auth.testing.routes import Policy, RouteHarness, null_db  # noqa: E402
from wildframe_auth.testing.suite import install_suite  # noqa: E402

SERVICE = "recommendation-service"

# covers: recommendation-service | * | authn
# covers: recommendation-service | GET /api/v1/recommendations/for-user/{user_id} | authz
# covers: recommendation-service | PUT /api/v1/recommendations/preferences/{user_id} | authz
# covers: recommendation-service | * | ratelimit


def _build() -> RouteHarness:
    policy = Policy(
        service=SERVICE,
        audience=settings.JWT_AUDIENCE,
        issuer=settings.JWT_ISSUER,
        public={
            "GET /health": "liveness probe, status-only body",
            "GET /ready": "readiness probe for the orchestrator, no data",
        },
        metrics_routes=("GET /metrics",),
        overrides={get_db: null_db},
        service_dir=Path(__file__).resolve().parents[1],
    )
    return RouteHarness(app, policy, matrix.service_routes(SERVICE)[0], settings)


HARNESS = install_suite(globals(), _build)

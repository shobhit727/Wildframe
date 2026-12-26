"""The real client address, through the real gateway and the real auth-service.

Both services run as their own processes (each has its own ``app`` package) and
talk over loopback. Distinct 127.0.0.x source addresses stand in for distinct
hosts: the gateway reaches auth from 127.0.0.1, which auth trusts; 127.0.0.6 is
the load balancer the gateway trusts; every other address is a client.

Needs ``WILDFRAME_TEST_REDIS_URL`` (both limiters run against it). CI provides
one; without it these skip locally and fail in CI.
"""

import os
import socket
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pytest
from redis import Redis
from sqlalchemy import create_engine

from app.models import Base

SERVICE = Path(__file__).parents[1]
GATEWAY_DIR = SERVICE.parent / "api-gateway"
SDK = SERVICE.parent.parent / "packages" / "sdk"
GATEWAY_PEER = "127.0.0.1"
LOAD_BALANCER = "127.0.0.6"
PASSWORD = "SecurePass123!"
SPOOF = "198.51.100.66"

REDIS_URL = os.environ.get("WILDFRAME_TEST_REDIS_URL")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start(code: str, cwd: Path, env: dict[str, str], log: Path) -> subprocess.Popen:
    path = os.pathsep.join(map(str, (cwd, SDK, SDK / "wildframe_compliance")))
    with log.open("w") as out:
        return subprocess.Popen(
            [sys.executable, "-c", code],
            cwd=cwd,
            # pytest-cov's variables would measure the child too, and the
            # gateway's package is also called "app".
            env={
                **{k: v for k, v in os.environ.items() if not k.startswith(("COV_", "COVERAGE_"))},
                "PYTHONPATH": path,
                "ENVIRONMENT": "development",
                **env,
            },
            stdout=out,
            stderr=subprocess.STDOUT,
        )


def _wait(url: str, process: subprocess.Popen, log: Path) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and process.poll() is None:
        try:
            httpx.get(url, timeout=1)
            return
        except httpx.TransportError:
            time.sleep(0.2)
    pytest.fail(f"{url} did not start:\n{log.read_text()[-3000:]}")


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    if not REDIS_URL:
        if os.environ.get("CI"):
            pytest.fail("CI must set WILDFRAME_TEST_REDIS_URL")
        pytest.skip("set WILDFRAME_TEST_REDIS_URL to a disposable Redis")
    # A database of its own, emptied so earlier runs' counters do not count.
    redis_url = f"{REDIS_URL.rsplit('/', 1)[0]}/14"
    with Redis.from_url(redis_url) as redis:
        redis.flushdb()

    tmp = tmp_path_factory.mktemp("stack")
    database = tmp / "auth.db"
    engine = create_engine(f"sqlite:///{database}")
    Base.metadata.create_all(engine)
    engine.dispose()

    auth_port, gateway_port = _free_port(), _free_port()
    # proxy_headers off: in a deployment the gateway is not on loopback, the only
    # peer uvicorn would take X-Forwarded-For from by itself.
    auth = _start(
        "import uvicorn; uvicorn.run('app.main:app', host='127.0.0.1', "
        f"port={auth_port}, proxy_headers=False)",
        SERVICE,
        {
            "DATABASE_URL": f"sqlite+aiosqlite:///{database}",
            "REDIS_URL": redis_url,
            "TRUSTED_PROXIES": GATEWAY_PEER,
        },
        tmp / "auth.log",
    )
    gateway = _start(
        "from types import MappingProxyType\n"
        "import uvicorn\n"
        "from app.middleware import ServiceRegistry\n"
        "ServiceRegistry.SERVICES = MappingProxyType("
        f"{{'auth': 'http://127.0.0.1:{auth_port}'}})\n"
        f"uvicorn.run('app.main:app', host='127.0.0.1', port={gateway_port}, "
        "proxy_headers=False)",
        GATEWAY_DIR,
        {
            "REDIS_URL": redis_url,
            "TRUST_PROXY": "true",
            "TRUSTED_PROXIES": LOAD_BALANCER,
            # Loopback clients have no country; production refuses this setting.
            "ALLOW_UNKNOWN_COUNTRY": "true",
            "RATE_LIMIT_AUTH": "1000",
            "RATE_LIMIT_BURST_AUTH": "1000",
        },
        tmp / "gateway.log",
    )
    try:
        _wait(f"http://127.0.0.1:{auth_port}/health", auth, tmp / "auth.log")
        _wait(f"http://127.0.0.1:{gateway_port}/health", gateway, tmp / "gateway.log")
        yield {
            "auth": f"http://127.0.0.1:{auth_port}/api/v1/auth",
            "gateway": f"http://127.0.0.1:{gateway_port}/auth/api/v1/auth",
            "database": database,
        }
    finally:
        for process in (gateway, auth):
            process.terminate()
            process.wait(timeout=30)


def _host(address: str) -> httpx.Client:
    return httpx.Client(transport=httpx.HTTPTransport(local_address=address), timeout=30)


def _audited_ip(stack, base: str, source: str, headers=None) -> str:
    """Register, fail a login from ``source``, and return the audited address."""
    email = f"{uuid.uuid4().hex}@example.com"
    with _host(source) as client:
        created = client.post(
            f"{stack[base]}/register",
            json={"email": email, "password": PASSWORD, "first_name": "A", "last_name": "B"},
        )
        assert created.status_code == 201, created.text
        failed = client.post(
            f"{stack[base]}/login",
            json={"email": email, "password": "Wrong-Password-1"},
            headers=headers,
        )
        assert failed.status_code == 401, failed.text
    db = sqlite3.connect(stack["database"])
    try:
        # A failed login's audit row carries no email; these calls are sequential.
        return db.execute("SELECT ip_address FROM login_audit ORDER BY rowid DESC").fetchone()[0]
    finally:
        db.close()


def _resend(client: httpx.Client, stack, headers=None) -> int:
    """One call that costs one unit of the per-IP quota (10 per hour)."""
    return client.post(
        f"{stack['gateway']}/resend-verification",
        json={"email": f"{uuid.uuid4().hex}@example.com"},
        headers=headers,
    ).status_code


def test_each_client_has_its_own_per_ip_bucket(stack):
    with _host("127.0.0.4") as noisy, _host("127.0.0.5") as other:
        assert [_resend(noisy, stack) for _ in range(11)] == [202] * 10 + [429]
        assert _resend(other, stack) == 202
        # Forged headers do not buy the throttled client a new bucket.
        for headers in ({"X-Real-IP": SPOOF}, {"X-Forwarded-For": SPOOF}):
            assert _resend(noisy, stack, headers) == 429


@pytest.mark.parametrize(
    "headers",
    [None, {"X-Real-IP": SPOOF}, {"X-Forwarded-For": SPOOF}, {"x-real-ip": f"{SPOOF}, {SPOOF}"}],
)
def test_audit_records_the_client_and_ignores_what_it_claims(stack, headers):
    assert _audited_ip(stack, "gateway", "127.0.0.7", headers) == "127.0.0.7"


def test_behind_the_load_balancer_only_the_entry_it_appended_counts(stack):
    headers = {"X-Forwarded-For": f"{SPOOF}, 203.0.113.7", "X-Real-IP": SPOOF}
    assert _audited_ip(stack, "gateway", LOAD_BALANCER, headers) == "203.0.113.7"


def test_a_caller_that_is_not_the_gateway_cannot_name_its_address(stack):
    headers = {"X-Real-IP": SPOOF, "X-Forwarded-For": SPOOF}
    assert _audited_ip(stack, "auth", "127.0.0.3", headers) == "127.0.0.3"

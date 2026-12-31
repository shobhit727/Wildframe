"""Generator-driven route harness: authn, authz/IDOR, error-shape and rate-limit checks.

One harness for every service. A service test file supplies a :class:`Policy`
(public allowlist with reasons, role-gated routes, exemptions, known failures) and the
harness drives every mounted route through the same checks with real RS256 tokens.
Only the outbound JWKS fetch is replaced; the service's own token verification runs.
"""

from __future__ import annotations

import base64
import contextlib
import json
import re
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jose import jwt

import wildframe_auth.verifier as _verifier

OWNER_PARAMS = ("user_id", "creator_id", "owner_id", "account_id", "profile_id", "admin_id")
LEAK_PATTERNS = (
    "Traceback",
    'File "',
    "sqlalchemy",
    "asyncpg",
    "psycopg",
    "SELECT ",
    "INSERT INTO",
    "UPDATE ",
    '.py", line',
)
CANARY = f"CANARY-{uuid.uuid4().hex}"
REASON_ISSUE_RE = re.compile(r"#\d+")


def _b64(n: int) -> str:
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


class Keys:
    def __init__(self, kid: str = "k1") -> None:
        self.kid = kid
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode()
        nums = key.public_key().public_numbers()
        self.jwks = {
            "keys": [
                {
                    "kty": "RSA",
                    "kid": kid,
                    "use": "sig",
                    "alg": "RS256",
                    "n": _b64(nums.n),
                    "e": _b64(nums.e),
                }
            ]
        }


GOOD = Keys()
FORGER = Keys()  # same kid, different key: a forged signature


@dataclass(frozen=True)
class Route:
    method: str
    path: str

    @property
    def key(self) -> str:
        return f"{self.method} {self.path}"

    @property
    def params(self) -> list[str]:
        return re.findall(r"{(\w+)}", self.path)

    def url(self, **values: str) -> str:
        out = self.path
        for p in self.params:
            out = out.replace("{" + p + "}", values.get(p) or str(uuid.uuid4()))
        return out


@dataclass
class Policy:
    service: str
    audience: str
    issuer: str
    #: "METHOD path" -> reason this route is intentionally reachable without a JWT.
    public: dict[str, str] = field(default_factory=dict)
    #: "METHOD path" -> required role (admin, ...). Lower roles must get 403/404.
    roles: dict[str, str] = field(default_factory=dict)
    #: owner-param route -> reason another identity may legitimately call it.
    owner_exempt: dict[str, str] = field(default_factory=dict)
    #: authenticated routes whose identity comes only from the token (no foreign id).
    caller_scoped: dict[str, str] = field(default_factory=dict)
    #: authenticated routes whose ownership is decided on a stored row in the handler.
    resource_owned: dict[str, str] = field(default_factory=dict)
    #: "check:METHOD path" -> issue ref (#N). Strict xfail: flips when fixed.
    known_failures: dict[str, str] = field(default_factory=dict)
    #: routes guarded by a static metrics bearer token in production.
    metrics_routes: tuple[str, ...] = ()
    #: "METHOD path" -> (limit, window) of limiters the service really enforces.
    rate_limited: dict[str, int] = field(default_factory=dict)
    #: extra claims per role, e.g. {"admin": {"arv": 0}}.
    role_claims: dict[str, dict] = field(default_factory=lambda: {"admin": {"arv": 0}})
    #: dependency overrides (db/session) applied for the whole run.
    overrides: dict[Callable, Callable] = field(default_factory=dict)
    #: context manager factory that makes *valid* tokens pass service-specific extras
    #: (e.g. the auth-version round trip). Negative checks never run inside it.
    valid_ctx: Callable[[], contextlib.AbstractContextManager] = contextlib.nullcontext
    #: extra headers for the positive-control request (e.g. a step-up credential).
    control_headers: Callable[[Any, Route], dict] = lambda h, r: {}
    #: sources scanned for undeclared limiters.
    service_dir: Path | None = None

    def validate(self, routes: list[Route]) -> None:
        keys = {r.key for r in routes}
        for name in ("public", "roles", "owner_exempt", "caller_scoped", "resource_owned"):
            stale = set(getattr(self, name)) - keys
            assert not stale, f"{name} lists routes that are not mounted: {sorted(stale)}"
        for k, why in {
            **self.public,
            **self.owner_exempt,
            **self.caller_scoped,
            **self.resource_owned,
        }.items():
            assert why.strip(), f"{k}: every allowlist entry needs a reason"
        for k, ref in self.known_failures.items():
            assert REASON_ISSUE_RE.search(ref), f"known failure {k} must reference an issue (#N)"
            assert k.split(":", 1)[1] in keys, f"known failure {k} names an unmounted route"


@dataclass
class Resp:
    status: int
    headers: dict[str, str]
    text: str

    def json(self) -> Any:
        return json.loads(self.text)


class NullSession:
    """A database that always fails with a canary message (proves 500s are opaque)."""

    def __getattr__(self, name: str) -> Any:
        async def boom(*a: Any, **k: Any) -> Any:
            raise RuntimeError(f"{CANARY} postgresql://u:pw@db/{name}")

        return boom

    def add(self, *a: Any, **k: Any) -> None:
        raise RuntimeError(f"{CANARY} add")


def null_db() -> Iterator[NullSession]:
    yield NullSession()


class RouteHarness:
    def __init__(
        self, app: Any, policy: Policy, routes: list[tuple[str, str]], settings: Any
    ) -> None:
        from starlette.testclient import TestClient

        self.app, self.policy, self.settings = app, policy, settings
        self.caller = str(uuid.uuid4())
        self.routes = [Route(m, p) for m, p in routes]
        policy.validate(self.routes)
        self._client_cls = TestClient

    # ---- tokens
    def mint(
        self,
        sub: str | None = None,
        role: str = "user",
        *,
        typ: str = "access",
        exp_delta: int = 900,
        aud: str | None = None,
        iss: str | None = None,
        keys: Keys = GOOD,
        extra: dict | None = None,
    ) -> str:
        now = int(time.time())
        claims = {
            "sub": sub or self.caller,
            "type": typ,
            "aud": aud or self.policy.audience,
            "iss": iss or self.policy.issuer,
            "role": role,
            "av": 0,
            "iat": now,
            "exp": now + exp_delta,
            "jti": uuid.uuid4().hex,
            **self.policy.role_claims.get(role, {}),
            **(extra or {}),
        }
        return jwt.encode(claims, keys.pem, algorithm="RS256", headers={"kid": keys.kid})

    def _alg_none(self) -> str:
        def enc(d: dict) -> str:
            return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")

        now = int(time.time())
        return (
            enc({"alg": "none", "typ": "JWT", "kid": "k1"})
            + "."
            + enc(
                {
                    "sub": str(uuid.uuid4()),
                    "type": "access",
                    "aud": self.policy.audience,
                    "iss": self.policy.issuer,
                    "role": "admin",
                    "arv": 0,
                    "av": 0,
                    "iat": now,
                    "exp": now + 900,
                }
            )
            + "."
        )

    # ---- plumbing
    @contextlib.contextmanager
    def session(self, monkeypatch: Any) -> Iterator[None]:
        async def fake_fetch(url: str, timeout: float = 5.0) -> dict:
            return GOOD.jwks

        monkeypatch.setattr(_verifier, "fetch_jwks", fake_fetch)
        _verifier.clear_jwks_cache()
        saved = dict(self.app.dependency_overrides)
        self.app.dependency_overrides.update(self.policy.overrides)
        try:
            yield
        finally:
            self.app.dependency_overrides.clear()
            self.app.dependency_overrides.update(saved)
            _verifier.clear_jwks_cache()

    def own(self, route: Route) -> dict[str, str]:
        """Path values that make the route's owner ids the default caller."""
        return {p: self.caller for p in route.params if p in OWNER_PARAMS}

    def call(
        self,
        route: Route,
        token: str | None = None,
        *,
        raw_auth: str | None = None,
        path_values: dict[str, str] | None = None,
        body: Any = None,
        headers: dict | None = None,
    ) -> Resp:
        headers = dict(headers or {})
        if raw_auth is not None:
            headers["Authorization"] = raw_auth
        elif token is not None:
            headers["Authorization"] = f"Bearer {token}"
        client = self._client_cls(self.app, raise_server_exceptions=False)
        kw: dict[str, Any] = {"headers": headers}
        if route.method in ("POST", "PUT", "PATCH"):
            kw["json"] = {} if body is None else body
        r = client.request(route.method, route.url(**(path_values or {})), **kw)
        return Resp(r.status_code, dict(r.headers), r.text)

    @contextlib.contextmanager
    def _prod(self, monkeypatch: Any) -> Iterator[None]:
        monkeypatch.setattr(self.settings, "ENVIRONMENT", "production")
        monkeypatch.setattr(self.settings, "METRICS_TOKEN", "metrics-secret", raising=False)
        yield

    # ---- classification
    def classify(self, r: Route) -> str:
        p = self.policy
        if r.key in p.metrics_routes:
            return "metrics"
        if r.key in p.public:
            return "public"
        if r.key in p.roles:
            return "role"
        owner = [x for x in r.params if x in OWNER_PARAMS]
        if owner and r.key not in p.owner_exempt:
            return "owner"
        if r.key in p.owner_exempt:
            return "owner_exempt"
        if r.key in p.caller_scoped:
            return "caller_scoped"
        if r.key in p.resource_owned:
            return "resource_owned"
        return "UNCLASSIFIED"

    def authz_verified(self) -> set[str]:
        return {r.key for r in self.routes if self.classify(r) in ("role", "owner")}

    def authz_expected(self) -> set[str]:
        """Routes whose authz check is real and not a tracked known failure."""
        return {k for k in self.authz_verified() if f"authz:{k}" not in self.policy.known_failures}

    def authz_exempt(self) -> dict[str, str]:
        """Routes where authz does not apply, with the reason (goes to readiness_exempt.yaml)."""
        out: dict[str, str] = {}
        for r in self.routes:
            kind, p = self.classify(r), self.policy
            if kind == "public":
                out[r.key] = f"public by design: {p.public[r.key]}"
            elif kind == "metrics":
                out[r.key] = (
                    "static metrics bearer token in production; no user identity or owned resource"
                )
            elif kind == "caller_scoped":
                out[r.key] = f"caller-scoped: {p.caller_scoped[r.key]}"
            elif kind == "owner_exempt":
                out[r.key] = f"cross-identity access is intended: {p.owner_exempt[r.key]}"
        return out

    # ---- checks (each returns a list of failure strings)
    def check_authn(self, r: Route, monkeypatch: Any) -> list[str]:
        kind = self.classify(r)
        if kind == "public":
            return []
        fails: list[str] = []
        ctx = self._prod(monkeypatch) if kind == "metrics" else contextlib.nullcontext()
        with ctx:
            variants: dict[str, dict] = {
                "no token": {},
                "malformed": {"raw_auth": "Bearer not-a-jwt"},
                "wrong scheme": {"raw_auth": "Basic dXNlcjpwdw=="},
                "empty bearer": {"raw_auth": "Bearer "},
                "expired": {"token": self.mint(role="admin", exp_delta=-3600)},
                "wrong aud": {"token": self.mint(role="admin", aud="someone-else")},
                "wrong iss": {"token": self.mint(role="admin", iss="https://evil.example")},
                "forged signature": {"token": self.mint(role="admin", keys=FORGER)},
                "alg none": {"token": self._alg_none()},
                "refresh type": {"token": self.mint(role="admin", typ="refresh")},
            }
            if kind == "metrics":
                variants["wrong metrics token"] = {"raw_auth": "Bearer nope"}
                variants["jwt is not the metrics credential"] = {"token": self.mint(role="admin")}
            for name, kw in variants.items():
                resp = self.call(r, **kw)
                if resp.status not in (401, 403):
                    fails.append(f"authn[{name}] {r.key}: got {resp.status}, want 401/403")
            # positive control: the harness is not vacuous (a valid credential is not rejected)
            with self.policy.valid_ctx():
                if kind == "metrics":
                    ok = self.call(r, raw_auth="Bearer metrics-secret")
                    if ok.status != 200:
                        fails.append(
                            f"authn[control] {r.key}: metrics token got {ok.status}, want 200"
                        )
                else:
                    role = self.policy.roles.get(r.key, "user")
                    ok = self.call(
                        r,
                        self.mint(role=role),
                        path_values=self.own(r),
                        headers=self.policy.control_headers(self, r),
                    )
                    if ok.status in (401, 403):
                        fails.append(f"authn[control] {r.key}: valid {role} token got {ok.status}")
        return fails

    def check_authz(self, r: Route) -> list[str]:
        kind = self.classify(r)
        fails: list[str] = []
        with self.policy.valid_ctx():
            if kind == "role":
                need = self.policy.roles[r.key]
                for lower in ("user", "creator"):
                    if lower == need:
                        continue
                    resp = self.call(r, self.mint(role=lower))
                    if resp.status not in (403, 404):
                        fails.append(
                            f"authz[role={lower}] {r.key}: got {resp.status}, want 403/404"
                        )
                if need == "admin":
                    stale = self.call(r, self.mint(role="admin", extra={"arv": 999}))
                    if stale.status not in (403, 404):
                        fails.append(f"authz[stale admin role version] {r.key}: got {stale.status}")
            elif kind == "owner":
                a, b = str(uuid.uuid4()), str(uuid.uuid4())
                pv = {p: a for p in r.params if p in OWNER_PARAMS}
                resp = self.call(r, self.mint(sub=b), path_values=pv)
                if resp.status not in (403, 404):
                    fails.append(
                        f"authz[IDOR user B -> user A] {r.key}: got {resp.status}, want 403/404"
                    )
                elif a in resp.text:
                    fails.append(f"authz[leak] {r.key}: owner id echoed in denial body")
                own = self.call(r, self.mint(sub=a), path_values=pv)
                if own.status in (401, 403):
                    fails.append(f"authz[control] {r.key}: owner got {own.status}")
        return fails

    def _bad_inputs(self, r: Route) -> Iterator[tuple[str, Resp]]:
        yield "anonymous", self.call(r)
        with self.policy.valid_ctx():
            role = self.policy.roles.get(r.key, "user")
            tok = self.mint(role=role)
            hd = self.policy.control_headers(self, r)
            yield "bad path ids", self.call(
                r, tok, path_values={p: "not-a-valid-id" for p in r.params}, headers=hd
            )
            yield "bad body", self.call(
                r, tok, path_values=self.own(r), body={"unexpected": [1, {"x": None}]}, headers=hd
            )
            yield "db failure", self.call(r, tok, path_values=self.own(r), headers=hd)

    def check_error_shape(self, r: Route, monkeypatch: Any) -> list[str]:
        fails: list[str] = []
        with self._prod(monkeypatch):
            for name, resp in self._bad_inputs(r):
                if resp.status < 400:
                    continue
                label = f"error-shape[{name}] {r.key} ({resp.status})"
                try:
                    body = resp.json()
                except ValueError:
                    fails.append(f"{label}: body is not JSON: {resp.text[:80]!r}")
                    continue
                probe = r.path in (
                    "/health",
                    "/ready",
                )  # probe payloads have their own documented shape
                if not isinstance(body, dict) or not (
                    probe or {"detail", "message", "error"} & set(body)
                ):
                    fails.append(f"{label}: no detail/message/error key: {str(body)[:80]}")
                blob = resp.text
                for pat in LEAK_PATTERNS:
                    if pat in blob:
                        fails.append(f"{label}: leaks {pat!r}")
                if CANARY in blob:
                    fails.append(f"{label}: exception text reached the client")
        return fails

    def check_rate_limit(self, r: Route, monkeypatch: Any, limit_ctx: Callable) -> list[str]:
        limit = self.policy.rate_limited[r.key]
        fails: list[str] = []
        with limit_ctx(limit), self.policy.valid_ctx():
            tok = self.mint()
            codes = [self.call(r, tok) for _ in range(limit + 2)]
        hit = [c for c in codes if c.status == 429]
        if not hit:
            fails.append(f"ratelimit {r.key}: no 429 after {limit + 2} calls")
        else:
            ra = {k.lower(): v for k, v in hit[0].headers.items()}.get("retry-after", "")
            if not ra.isdigit() or int(ra) <= 0:
                fails.append(f"ratelimit {r.key}: 429 without positive Retry-After ({ra!r})")
        return fails

    def undeclared_limiters(self) -> list[str]:
        """Source files that enforce a limiter while the policy declares none."""
        if self.policy.rate_limited or not self.policy.service_dir:
            return []
        rx = re.compile(r"status_code\s*=\s*429|HTTP_429|slowapi|RateLimiter|rate_limit\(")
        return [
            str(p)
            for p in (self.policy.service_dir / "app").rglob("*.py")
            if rx.search(p.read_text())
        ]


def assert_clean(fails: list[str]) -> None:
    assert not fails, "\n".join(fails)

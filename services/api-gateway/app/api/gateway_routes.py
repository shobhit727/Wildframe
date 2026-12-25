"""API Gateway routes - proxy requests to backend services."""

import logging
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from wildframe_observability.logging import get_correlation_id, get_request_id

from app.core.settings import settings
from app.middleware import (
    RequestBodyLimitError,
    ServiceRegistry,
    _derive_real_ip,
    get_current_user,
    get_optional_user,
    get_shared_client,
)

logger = logging.getLogger(__name__)
router = APIRouter()

# Headers that must not be forwarded upstream (host is re-set by httpx/ASGI
# servers; the client would otherwise get the gateway's own responses).
_PROXY_AGENT_HEADERS = frozenset({"host", "content-length"})

# Hop-by-hop headers that must not be relayed back to the client.
_HOP_BY_HOP_HEADERS = frozenset(
    {
        "transfer-encoding",
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "trailers",
        "upgrade",
    }
)


def _find_body_limit_error(exc: BaseException) -> RequestBodyLimitError | None:
    """Return the first RequestBodyLimitError inside a (nested) exception group."""
    if isinstance(exc, RequestBodyLimitError):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        for inner in exc.exceptions:
            found = _find_body_limit_error(inner)
            if found is not None:
                return found
    return None


def _error_response(status_code: int, detail: str, request: Request) -> HTTPException:
    """Create HTTPException with request ID in detail for correlation (#466)."""
    request_id = get_request_id() or request.headers.get("x-request-id") or "unknown"
    return HTTPException(
        status_code=status_code,
        detail={"error": detail, "request_id": request_id},
    )


# Health and service-list routes must be registered BEFORE the catch-all
# proxy below, otherwise "{service:path}" swallows them.
@router.get("/gateway/health")
async def gateway_health(request: Request):
    """Gateway liveness probe — see /ready for dependency verification."""
    return {"status": "healthy", "service": "api-gateway"}


@router.get("/gateway/ready")
async def gateway_ready(request: Request):
    """Gateway readiness probe — bounded Redis ping (max 2s).

    Returns 503 with a checks dict when Redis is unavailable; never exposes
    connection strings or credentials.
    """
    import asyncio

    checks: dict[str, str] = {}
    overall = "ready"
    redis_client = request.app.state.redis_client
    if redis_client is None:
        checks["redis"] = "down"
        overall = "not_ready"
    else:
        try:
            await asyncio.wait_for(redis_client.ping(), timeout=2.0)
            checks["redis"] = "ok"
        except TimeoutError:
            checks["redis"] = "timeout"
            overall = "not_ready"
        except Exception:  # noqa: BLE001
            checks["redis"] = "down"
            overall = "not_ready"
    payload = {
        "status": overall,
        "service": "api-gateway",
        "checks": checks,
    }
    if overall != "ready":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=payload,
        )
    return payload


async def require_gateway_admin(
    current_user: Annotated[dict, Depends(get_current_user)],
) -> dict:
    """Require a verified admin bearer token for the gateway's own operator routes.

    The proxy is transparent and defers authorization to upstream services, but
    ``/gateway/services`` is answered by the gateway itself, so nothing upstream
    can protect it: without this an anonymous caller could enumerate the
    internal service registry (#1305).
    """
    if current_user.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Administrator privileges required"
        )
    return current_user


@router.get("/gateway/services")
async def list_services(_admin: Annotated[dict, Depends(require_gateway_admin)]):
    """List available services (administrators only: exposes the internal service map)."""
    return {
        "services": list(ServiceRegistry.SERVICES.keys()),
        "total": len(ServiceRegistry.SERVICES),
    }


@router.api_route("/{service:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def proxy_request(
    request: Request,
    service: str,
    current_user: Annotated[dict | None, Depends(get_optional_user)],
):
    """Proxy request to appropriate backend service.

    The proxy is transparent: the upstream status code, headers, and body are
    passed through unchanged so the frontend sees the real HTTP response.
    Authentication is delegated to the upstream services; the gateway only
    inspects (and does not require) the bearer token.
    """
    # Route to service
    url, path = ServiceRegistry.route_request(f"/{service}")
    if not url:
        raise _error_response(404, "Service not found", request)
    # Service-to-service routes are reached directly, never through the gateway.
    if "internal" in path.lower().split("/"):
        raise _error_response(404, "Not found", request)

    # Enforce per-client rate limits (user id when authenticated, IP otherwise).
    from app.main import rate_limiter  # late import: set in startup

    service_name = service.split("/")[0]
    # Filing a copyright notice needs no account, so it has a tight bucket of
    # its own that other moderation traffic does not use up.
    if request.method == "POST" and path.rstrip("/") == "/api/v1/moderation/notices":
        service_name = "notices"
    # Key the limiter on the same client address the rest of the gateway
    # already trusts (#130). _derive_real_ip is TRUST_PROXY-gated and validates
    # the immediate peer against TRUSTED_PROXIES before walking the
    # X-Forwarded-For chain right-to-left, so a caller cannot pick its own
    # bucket by sending a header; it falls back to the socket address
    # otherwise. Reusing it is deliberate — a second, ungated derivation here
    # is exactly how the limiter and the header sanitizer drifted apart.
    #
    # X-Real-IP is intentionally not consulted. It carries no chain, so there
    # is no way to distinguish a proxy-set value from a caller-forged one, and
    # no component in the deployed stack emits it.
    socket_ip = request.client.host if request.client else "unknown"
    real_ip = _derive_real_ip(socket_ip, request.headers.get("x-forwarded-for"))
    account_id = str(current_user.get("sub")) if current_user and current_user.get("sub") else None
    device_id = request.headers.get("x-device-id")
    concurrency_lease: str | None = None
    if rate_limiter:
        allowed, concurrency_lease = await rate_limiter.acquire_rate_limits(
            real_ip, service_name, path, account_id=account_id, device_id=device_id
        )
        if not allowed:
            raise _error_response(429, "Rate limit exceeded", request)

    # Forward request using shared AsyncClient (#123)
    try:
        client = get_shared_client()
        original_host = request.headers.get("host", "")
        headers = {
            k: v for k, v in request.headers.items() if k.lower() not in _PROXY_AGENT_HEADERS
        }
        if original_host:
            headers["host"] = original_host
        # Propagate the gateway-generated IDs upstream so the ID a user quotes
        # appears in every backend log line and event (the client's copies were
        # stripped by HeaderSanitizerMiddleware).
        for name, value in (
            ("x-request-id", get_request_id()),
            ("x-correlation-id", get_correlation_id()),
        ):
            if value:
                headers[name] = value
        forward_url = f"{url}{path}"
        if request.url.query:
            forward_url = f"{forward_url}?{request.url.query}"

        # Stream the request body instead of buffering it: BodyLimitMiddleware
        # has already replaced request.stream() with a generator that enforces
        # the byte budget and the decompression-bomb ratio, so reading it here
        # never materialises the whole body (#231, #417). Methods outside this
        # set send no content at all.
        if request.method in ("POST", "PUT", "PATCH"):

            async def body_stream():
                async for chunk in request.stream():
                    yield chunk

            content = body_stream()
        else:
            content = None

        async with client.stream(
            method=request.method,
            url=forward_url,
            headers=headers,
            content=content,
        ) as response:
            # Count the upstream response as it arrives so an oversized or
            # endless body is refused instead of being fully buffered here.
            # Everything below must happen inside the context manager — the
            # response is closed on exit.
            chunks: list[bytes] = []
            total = 0
            async for chunk in response.aiter_raw():
                total += len(chunk)
                if total > settings.MAX_RESPONSE_BODY_SIZE:
                    raise _error_response(502, "Response body too large", request)
                chunks.append(chunk)
            payload = Response(content=b"".join(chunks), status_code=response.status_code)
            # Header names the upstream listed in Connection are hop-by-hop for
            # this hop too, and content-length is ours to recompute from the
            # bytes we actually buffered.
            connection_headers = {
                name.strip().lower() for name in response.headers.get("connection", "").split(",")
            }
            excluded_headers = _HOP_BY_HOP_HEADERS | connection_headers | {"content-length"}
            # Copy raw (not .items()) so duplicate fields survive verbatim.
            payload.raw_headers.extend(
                (name.lower(), value)
                for name, value in response.headers.raw
                if name.decode("latin-1").lower() not in excluded_headers
            )
            return payload
    except HTTPException:
        raise
    except BaseExceptionGroup as group:
        # Starlette's BaseHTTPMiddleware reads the request body inside an anyio
        # task group, so an error raised by the body stream reaches us wrapped
        # in an ExceptionGroup. The over-limit case is the CLIENT's fault: say
        # 413 instead of blaming the upstream with a 502 (#801). Anything else
        # in the group is an upstream/gateway failure and keeps the 502 below.
        too_large = _find_body_limit_error(group)
        if too_large is None:
            logger.error(
                "Error proxying request to %s%s: %s",
                url,
                path,
                group,
                exc_info=group,
            )
            raise _error_response(502, "Bad gateway", request)
        logger.warning("Rejected oversized request body for %s%s: %s", url, path, too_large)
        raise _error_response(413, "Request body too large", request)
    except RequestBodyLimitError as exc:
        logger.warning("Rejected oversized request body for %s%s: %s", url, path, exc)
        raise _error_response(413, "Request body too large", request)
    except httpx.TimeoutException as exc:
        logger.error("Timeout calling %s%s: %s", url, path, exc.__class__.__name__)
        raise _error_response(504, "Service timeout", request)
    except Exception as e:  # noqa: BLE001
        # Still a catch-all for everything the upstream hop can throw (connect
        # and protocol errors, a missing shared client, ...) -- two existing
        # tests pin that contract as 502. It no longer sees body-limit errors
        # (handled above) and it now logs the traceback.
        logger.error("Error proxying request to %s%s: %s", url, path, e, exc_info=True)
        raise _error_response(502, "Bad gateway", request)
    finally:
        if rate_limiter and concurrency_lease:
            await rate_limiter.release_rate_limits(
                concurrency_lease,
                real_ip,
                service_name,
                path,
                account_id=account_id,
                device_id=device_id,
            )

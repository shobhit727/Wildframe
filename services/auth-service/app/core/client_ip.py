"""The address of the client a request came from.

Behind the api-gateway the socket peer is the gateway itself, so per-IP limits
and audit records keyed on it lumped every user together. The gateway removes
any ``X-Real-IP`` a client sends and sets its own on every request; that header
is believed only when the peer is in ``TRUSTED_PROXIES`` (the gateway's
addresses), the same allowlist mechanism the gateway applies to its own proxies.
``X-Forwarded-For`` is never read here: walking the proxy chain is the gateway's
job. An empty allowlist trusts nobody.
"""

import ipaddress

from fastapi import Request

from app.core.settings import settings


def _in(address: str, allowlist: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    for entry in allowlist.split(","):
        try:
            if ip in ipaddress.ip_network(entry.strip(), strict=False):
                return True
        except ValueError:
            continue
    return False


def client_ip(request: Request) -> str:
    """The client's address, or ``"unknown"`` when there is no socket peer."""
    peer = request.client.host if request.client else "unknown"
    values = request.headers.getlist("x-real-ip")
    if len(values) != 1 or not _in(peer, settings.TRUSTED_PROXIES):
        return peer
    try:
        return str(ipaddress.ip_address(values[0]))
    except ValueError:
        return peer

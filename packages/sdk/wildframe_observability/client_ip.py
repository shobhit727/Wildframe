"""The client's address for services behind the api-gateway.

The socket peer there is the gateway, so per-client limits and audit records
must use the address the gateway forwards. The gateway removes any
``X-Real-IP`` a client sends and sets its own on every request; that header is
believed only when the peer is in the service's ``TRUSTED_PROXIES`` (the
gateway's addresses). An empty allowlist trusts nobody.
"""

import ipaddress

from starlette.requests import Request


def _in(address: str, allowlist: str) -> bool:
    """True when the address is inside one of the comma-separated networks in the allowlist."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    # A dual-stack socket reports an IPv4 peer as ::ffff:a.b.c.d.
    ip = getattr(ip, "ipv4_mapped", None) or ip
    for entry in allowlist.split(","):
        try:
            if ip in ipaddress.ip_network(entry.strip(), strict=False):
                return True
        except ValueError:
            continue
    return False


def client_ip(request: Request, trusted_proxies: str) -> str:
    """The client's address, or ``"unknown"`` when there is no socket peer."""
    peer = request.client.host if request.client else "unknown"
    if not _in(peer, trusted_proxies):
        return peer
    values = request.headers.getlist("x-real-ip")
    if len(values) != 1:
        return peer
    try:
        return str(ipaddress.ip_address(values[0]))
    except ValueError:
        return peer


def limit_key(address: str) -> str:
    """The part of an address a rate limit counts.

    One IPv6 subscriber normally holds a whole /64, so those are counted
    together. IPv4 (also when written as IPv6) and non-addresses are unchanged.
    """
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if ip.version == 4:
        return str(ip)
    if ip.ipv4_mapped:
        return str(ip.ipv4_mapped)
    return str(ipaddress.ip_network((int(ip) >> 64 << 64, 64)).network_address)

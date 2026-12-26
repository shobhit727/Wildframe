"""Map compose service names to loopback addresses (HS_HOSTMAP="name=ip,...").

The gateway calls http://<service>:8000. On a host each service binds its own
loopback address, so names are resolved here instead of editing /etc/hosts.
uvloop does not use socket.getaddrinfo: run uvicorn with --loop asyncio.
"""

import os
import socket

_MAP = dict(p.split("=", 1) for p in os.environ.get("HS_HOSTMAP", "").split(",") if "=" in p)
_orig = socket.getaddrinfo


def _getaddrinfo(host, *args, **kwargs):
    name = host.decode("ascii", "ignore") if isinstance(host, bytes | bytearray) else host
    return _orig(_MAP.get(name, host), *args, **kwargs)


socket.getaddrinfo = _getaddrinfo

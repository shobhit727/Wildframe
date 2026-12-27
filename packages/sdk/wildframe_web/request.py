"""What our layers need to read from a request scope."""

from __future__ import annotations

import re

from starlette.datastructures import URL
from starlette.types import Scope

# Characters a URL parser treats specially. A client can put them in the decoded
# path with percent encoding.
_SPECIAL = re.compile(r"[?#\t\r\n]")


def url_path(scope: Scope) -> str:
    """Exactly ``Request(scope).url.path``, without building the URL when it cannot differ.

    The URL parser cuts the path at ``?`` and ``#``, drops tabs and newlines,
    reads a leading ``//`` as a host and fails on some Host headers and query
    strings. Only an ordinary request takes the short way.
    """
    path: str = scope["path"]
    if (
        path[:1] == "/"
        and path[1:2] != "/"
        and _SPECIAL.search(path) is None
        and scope.get("query_string", b"").isascii()
    ):
        for name, value in scope["headers"]:
            if name == b"host" and b"[" in value:
                break
        else:
            return path
    return URL(scope=scope).path

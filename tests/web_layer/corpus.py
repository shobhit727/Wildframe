"""Requests as raw bytes. A case is a list of steps for one connection."""

from __future__ import annotations


def request(method: str, path: str, *headers: str, body: bytes = b"", host: str = "test") -> bytes:
    lines = [f"{method} {path} HTTP/1.1"]
    if host is not None:
        lines.append(f"Host: {host}")
    lines.extend(headers)
    if body and not any(h.lower().startswith(("content-length", "transfer-")) for h in headers):
        lines.append(f"Content-Length: {len(body)}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body


def one(data: bytes) -> list[tuple]:
    return [("send", data)]


RID = "X-Request-ID: 11111111-2222-3333-4444-555555555555"
CID = "X-Correlation-ID: abc-123"
ORIGIN = "Origin: https://ok.example"
BAD_ORIGIN = "Origin: https://evil.example"
CHUNKED = b"3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n"


def synthetic() -> dict[str, list[tuple]]:
    cases = {
        "200": one(request("GET", "/json")),
        "200-ids": one(request("GET", "/json", RID, CID)),
        "200-bad-ids": one(request("GET", "/json", "X-Request-ID: a b<>", "X-Correlation-ID: \t")),
        "200-dup-ids": one(request("GET", "/json", RID, "x-request-id: second")),
        "health": one(request("GET", "/health")),
        "favicon": one(request("GET", "/favicon.ico")),
        "metrics": one(request("GET", "/metrics")),
        "template": one(request("GET", "/items/7")),
        "404": one(request("GET", "/nope")),
        "405": one(request("DELETE", "/json")),
        "413": one(request("GET", "/limit/413")),
        "422": one(request("GET", "/items/x")),
        "429": one(request("GET", "/limit/429")),
        "451": one(request("GET", "/limit/451")),
        "204": one(request("GET", "/status/204")),
        "304": one(request("GET", "/status/304")),
        "500": one(request("GET", "/boom", RID)),
        "500-chain": one(request("GET", "/boom-chain")),
        "cors-preflight": one(
            request("OPTIONS", "/json", ORIGIN, "Access-Control-Request-Method: GET")
        ),
        "cors-preflight-bad": one(
            request("OPTIONS", "/json", BAD_ORIGIN, "Access-Control-Request-Method: GET")
        ),
        "cors-simple": one(request("GET", "/json", ORIGIN)),
        "cors-simple-bad": one(request("GET", "/json", BAD_ORIGIN)),
        "cors-500": one(request("GET", "/boom", ORIGIN)),
        "head": one(request("HEAD", "/head")),
        "head-health": one(request("HEAD", "/health")),
        "odd-method": one(request("PURGE", "/json")),
        "options-star": one(request("OPTIONS", "*")),
        "stream": one(request("GET", "/stream")),
        "stream-http10": one(b"GET /stream HTTP/1.0\r\nHost: test\r\n\r\n"),
        "stream-log": one(request("GET", "/stream-log")),
        "stream-fail": one(request("GET", "/stream-fail")),
        "stream-fail-length": one(request("GET", "/stream-fail-length")),
        "range": one(request("GET", "/file", "Range: bytes=10-19")),
        "range-many": one(request("GET", "/file", "Range: bytes=0-1,5-6")),
        "range-bad": one(request("GET", "/file", "Range: bytes=5000-")),
        "file": one(request("GET", "/file")),
        "body": one(request("POST", "/echo", body=b"hello")),
        "body-empty": one(request("POST", "/echo", "Content-Length: 0")),
        "body-chunked": one(request("POST", "/echo", "Transfer-Encoding: chunked") + CHUNKED),
        "body-chunked-empty": one(
            request("POST", "/echo", "Transfer-Encoding: chunked") + b"0\r\n\r\n"
        ),
        "body-in-parts": [
            ("send", request("POST", "/chunks", "Transfer-Encoding: chunked")),
            ("sleep", 0.03),
            ("send", b"3\r\nabc\r\n"),
            ("sleep", 0.03),
            ("send", b"2\r\nde\r\n"),
            ("sleep", 0.03),
            ("send", b"0\r\n\r\n"),
        ],
        "body-length-in-parts": [
            ("send", request("POST", "/chunks", "Content-Length: 6")),
            ("sleep", 0.03),
            ("send", b"abc"),
            ("sleep", 0.03),
            ("send", b"def"),
        ],
        "body-ignored": one(request("POST", "/ignore-body", body=b"x" * 200_000)),
        "body-read-then-receive": one(request("POST", "/read-after-body", body=b"x")),
        "expect-100": [
            ("send", request("POST", "/echo", "Content-Length: 3", "Expect: 100-continue")),
            ("sleep", 0.05),
            ("send", b"abc"),
        ],
        "dup-headers": one(request("GET", "/dup-headers", RID)),
        "context": one(request("GET", "/context")),
        "keep-alive": [
            ("send", request("GET", "/context")),
            ("sleep", 0.05),
            ("send", request("GET", "/json")),
        ],
        "pipelining": one(
            request("GET", "/context") + request("GET", "/json") + request("GET", "/boom")
        ),
        "pipelining-after-stream": one(request("GET", "/stream") + request("GET", "/context")),
        "connection-close": one(request("GET", "/json", "Connection: close")),
        "gone-before-answer": [("send", request("GET", "/slow")), ("sleep", 0.02), ("close",)],
        "gone-before-body": [
            ("send", request("POST", "/slow-read", "Content-Length: 100") + b"abc"),
            ("sleep", 0.03),
            ("close",),
        ],
        "gone-during-answer": [
            ("send", request("GET", "/stream-endless")),
            ("read", 2000),
            ("close",),
        ],
        "slow-client": [("send", request("GET", "/big")), ("sleep", 0.3)],
        "background": one(request("GET", "/background")),
        "background-fail": one(request("GET", "/background-fail")),
        "raw-nothing": one(request("GET", "/raw/nothing")),
        "raw-unfinished": one(request("GET", "/raw/unfinished")),
        "raw-single": one(request("GET", "/raw/single")),
        "raw-extra": one(request("GET", "/raw/extra")),
        "path-encoded-question": one(request("GET", "/items/1%3Fx")),
        "path-encoded-hash": one(request("GET", "/health%23x")),
        "path-encoded-newline": one(request("GET", "/hea%0Alth")),
        "path-double-slash": one(request("GET", "//health/x")),
        "host-bracket": one(request("GET", "/json", host="[zz]")),
        "host-bad-v6": one(request("GET", "/json", host="[a:.]")),
        "host-odd": one(request("GET", "/json", host="a/b?c")),
        "no-host": one(request("GET", "/json", host=None)),
        "query-latin-1": one(request("GET", "/json?q=\xff")),
        "websocket": one(
            request(
                "GET",
                "/ws",
                "Upgrade: websocket",
                "Connection: Upgrade",
                "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==",
                "Sec-WebSocket-Version: 13",
            )
        ),
        "shutting-down": one(request("GET", "/shutting-down")),
        "after-all": one(request("GET", "/metrics")),
    }
    return cases


def from_routes(app) -> dict[str, list[tuple]]:
    """Every route and method of a real application, plain, plus the common cases."""
    cases: dict[str, list[tuple]] = {}
    for route in app.routes:
        methods = sorted(getattr(route, "methods", None) or [])
        path = getattr(route, "path", "")
        if not methods or not path:
            continue
        concrete = path.replace("{path:path}", "a/b")
        while "{" in concrete:
            start, end = concrete.index("{"), concrete.index("}")
            concrete = concrete[:start] + "1" + concrete[end + 1 :]
        for method in methods:
            body = b'{"a": 1}' if method in ("POST", "PUT", "PATCH") else b""
            headers = ["Content-Type: application/json"] if body else []
            cases[f"route {method} {path}"] = one(request(method, concrete, *headers, body=body))
    first = "/health"
    cases.update(
        {
            "404": one(request("GET", "/no/such/thing")),
            "405": one(request("PURGE", first)),
            "413": one(request("POST", "/api/v1/content", body=b"x" * 2_000_000)),
            "422": one(request("GET", "/api/v1/content?limit=zzz")),
            "head": one(request("HEAD", first)),
            "cors-preflight": one(
                request(
                    "OPTIONS",
                    "/api/v1/content",
                    "Origin: http://localhost:3000",
                    "Access-Control-Request-Method: GET",
                )
            ),
            "cors-preflight-bad": one(
                request("OPTIONS", first, BAD_ORIGIN, "Access-Control-Request-Method: GET")
            ),
            "cors-simple": one(request("GET", first, "Origin: http://localhost:3000")),
            "cors-bad": one(request("GET", first, BAD_ORIGIN)),
            "keep-alive": [
                ("send", request("GET", first)),
                ("sleep", 0.1),
                ("send", request("GET", "/", RID, CID)),
            ],
            "pipelining": one(request("GET", "/") + request("GET", first)),
            "gone-before-body": [
                ("send", request("POST", "/api/v1/content", "Content-Length: 100") + b"abc"),
                ("sleep", 0.05),
                ("close",),
            ],
            "after-all": one(request("GET", "/metrics")),
        }
    )
    return cases

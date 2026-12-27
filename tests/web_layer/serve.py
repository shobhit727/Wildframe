"""One server process for one stack: serve an app, send the corpus, record everything.

    python serve.py --stack old|new --app synthetic[:variant]|module:attr --out FILE

The journal of a case holds, in the order they happened: log lines, metric
changes, spans, every ASGI message between uvicorn and the application with the
context it was sent in, and the bytes read from the socket. Clock, request and
trace IDs are frozen.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import itertools
import json
import logging
import os
import re
import sys
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SDK = REPO / "packages" / "sdk"
sys.path[:0] = [str(HERE), str(SDK), str(SDK / "wildframe_auth"), str(SDK / "wildframe_compliance")]

journal: list[str] = []


def note(*parts: object) -> None:
    journal.append(" ".join(str(p) for p in parts))


# ---------------------------------------------------------------------------
# Frozen clock and IDs
# ---------------------------------------------------------------------------


class Clock:
    """Stands in for the ``time`` module of the middleware: each call is 1 ms later."""

    def __init__(self) -> None:
        self.ticks = itertools.count()

    def monotonic(self) -> float:
        return next(self.ticks) / 1000


class Frozen(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


uuids = itertools.count(1)


def fake_uuid4() -> uuid.UUID:
    return uuid.UUID(int=next(uuids), version=4)


# ---------------------------------------------------------------------------
# Tracebacks: the old stack has starlette's middleware frames, the new one ours.
# Exception types, messages, chaining and application frames must still agree.
# ---------------------------------------------------------------------------


def trim(text: str) -> str:
    kept, app_frame = [], False
    for line in text.splitlines():
        if line.startswith('  File "'):
            app_frame = "apps.py" in line or "/services/" in line and "site-packages" not in line
            if app_frame:
                kept.append(re.sub(r", line \d+", "", line))
        elif line.startswith("    "):
            if app_frame and not set(line.strip()) <= {"^", "~"}:
                kept.append(line)
        elif line.strip() and not line.startswith(("  +", "  |", "Traceback ")):
            app_frame = False
            kept.append(line)
    # What call_next and its task group put in front of the application's own
    # chain: anyio's EndOfStream or ExceptionGroup, and the sentence that links it.
    text = "\n".join(kept)
    text = re.sub(r"^\s*(anyio\.EndOfStream\n)?The above exception was the direct[^\n]*\n", "", text)
    return text


class Capture(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        from wildframe_observability.logging import get_request_id

        text = record.getMessage()
        if record.exc_info and record.exc_info[1]:
            text += "\n" + trim("".join(traceback.format_exception(*record.exc_info)))
        note("server-log", record.name, record.levelname, text, "rid=" + get_request_id())


def capture_logs() -> None:
    from wildframe_observability.logging import JSONFormatter

    original = JSONFormatter.format

    def format(self, record):  # every structured line, whichever handler asks
        line = original(self, record)
        entry = json.loads(line)
        if "exception" in entry:
            # The formatter strips newlines, so trim from the record itself.
            entry["exception"] = trim("".join(traceback.format_exception(*record.exc_info)))
        note("log", json.dumps(entry))
        return line

    JSONFormatter.format = format
    for name in ("uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers = [Capture()]
        logger.setLevel(logging.INFO)
        logger.propagate = False


def capture_metrics() -> None:
    from prometheus_client import Counter, Gauge, Histogram

    def wrap(cls, method):
        original = getattr(cls, method)

        def recorded(self, *args, **kwargs):
            note("metric", self._name, self._labelvalues, method, *args)
            return original(self, *args, **kwargs)

        setattr(cls, method, recorded)

    wrap(Counter, "inc")
    wrap(Gauge, "inc")
    wrap(Gauge, "dec")
    wrap(Histogram, "observe")


def metric_samples() -> list[str]:
    from prometheus_client import REGISTRY

    return sorted(
        f"{s.name} {sorted(s.labels.items())} {s.value}"
        for family in REGISTRY.collect()
        if family.name.startswith("http_")
        for s in family.samples
        if not s.name.endswith("_created")
    )


def instrument(app) -> None:
    from opentelemetry import trace
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
    from opentelemetry.sdk.trace.id_generator import IdGenerator

    class Ids(IdGenerator):
        def __init__(self):
            self.n = itertools.count(1)

        def generate_span_id(self):
            return next(self.n)

        def generate_trace_id(self):
            return next(self.n)

    class Record(SpanProcessor):
        def on_end(self, span):
            note(
                "span",
                span.name,
                span.kind.name,
                format(span.context.span_id, "x"),
                format(span.parent.span_id, "x") if span.parent else "-",
                span.status.status_code.name,
                sorted((k, str(v)) for k, v in (span.attributes or {}).items() if "port" not in k),
                [
                    (e.name, sorted((k, str(v)) for k, v in e.attributes.items() if "trace" not in k))
                    for e in span.events
                ],
            )

    provider = TracerProvider(id_generator=Ids())
    provider.add_span_processor(Record())
    trace.set_tracer_provider(provider)
    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider)


def tap(app):
    """Outermost: what reaches uvicorn, and the context at that moment."""

    async def tapped(scope, receive, send):
        from opentelemetry import trace
        from wildframe_observability.logging import get_correlation_id, get_request_id

        def context():
            span = trace.get_current_span().get_span_context()
            return f"rid={get_request_id()} cid={get_correlation_id()} span={span.span_id:x}"

        if scope["type"] != "http":
            return await app(scope, receive, send)
        note("request", scope["method"], scope["path"], context())

        async def received():
            message = await receive()
            note("receive", message["type"], len(message.get("body", b"")), message.get("more_body"))
            return message

        async def sent(message):
            if message["type"] == "http.response.start":
                note("send", message["type"], message["status"], list(message["headers"]), context())
            else:
                body = message.get("body", b"")
                note("send", message["type"], len(body), message.get("more_body", False), context())
            await send(message)

        try:
            await app(scope, received, sent)
        except BaseException as exc:
            note("raised", type(exc).__name__, exc, context())
            raise
        else:
            note("returned", context())

    return tapped


# ---------------------------------------------------------------------------
# The stacks
# ---------------------------------------------------------------------------


def use_stack(stack: str, plant: str) -> None:
    import wildframe_observability
    import wildframe_observability.metrics as metrics
    import wildframe_observability.middleware as middleware
    import wildframe_observability.wire as wire
    import wildframe_web

    for module in (wildframe_observability, wildframe_web):
        assert module.__file__.startswith(str(SDK)), module.__file__
    import reference

    clock = Clock()
    metrics.time = middleware.time = reference.time = clock
    uuid.uuid4 = fake_uuid4
    sys.modules["wildframe_observability.logging"].datetime = Frozen
    import starlette.responses

    starlette.responses.token_hex = lambda n=None: "0" * (2 * (n or 32))  # range boundaries
    if stack == "old":
        for name in ("CorrelationMiddleware", "RequestLoggingMiddleware", "MetricsMiddleware"):
            for module in (wire, wildframe_observability, middleware, metrics):
                if hasattr(module, name):
                    setattr(module, name, getattr(reference, name))
    if plant:
        import planted

        planted.apply(plant)


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


async def run_case(server, port: int, steps: list[tuple]) -> None:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    received = bytearray()

    async def read_some(wait: float) -> bool:
        try:
            data = await asyncio.wait_for(reader.read(65536), wait)
        except (asyncio.TimeoutError, ConnectionError):
            return False
        received.extend(data)
        return bool(data)

    closed = False
    for step in steps:
        if step[0] == "send":
            writer.write(step[1])
            await writer.drain()
        elif step[0] == "sleep":
            await asyncio.sleep(step[1])
        elif step[0] == "read":
            while len(received) < step[1] and await read_some(1):
                pass
        elif step[0] == "close":
            writer.close()
            closed = True
    quiet = 0
    while not closed and quiet < 2:
        if await read_some(0.15):
            quiet = 0
        else:
            quiet = quiet + 1 if not server.server_state.tasks else 0
            if reader.at_eof():
                await asyncio.sleep(0.02)  # a read at end of file does not yield
                if not server.server_state.tasks:
                    break
    writer.close()
    for _ in range(400):
        if not server.server_state.tasks:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.03)
    # When the application's coroutine ends, after the last byte, is scheduling
    # only: the old stack still had tasks to wind down. Keep it, at the end.
    journal.sort(key=lambda line: (line.startswith("returned "), line * line.startswith("returned ")))
    note("tasks-left", len(server.server_state.tasks))
    if not closed and len(received) > 100_000:
        note("wire", len(received), bytes(received[:300]), hash_of(received))
    elif not closed:
        note("wire", bytes(received))


def hash_of(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def normalise(line: str) -> str:
    """Drop what differs from run to run whatever the stack is."""
    line = re.sub(r"Date: [^\\]+GMT", "Date: -", line)  # the websocket library's own
    if "# HELP" in line:  # a scrape: process figures and creation times vary
        kept = re.findall(r"http_(?:requests_total|request_duration|active)[^\\]*", line)
        kept = [k for k in kept if "_created" not in k]
        head = re.sub(r"content-length: \d+", "content-length: -", line.split("\\r\\n\\r\\n")[0])
        return head + " " + " | ".join(kept)
    line = re.sub(r"(http\.response\.body) \d{4,6} ", r"\1 N ", line)
    return re.sub(r"(b'content-length', b')\d{4,6}'", r"\1N'", line)


def number_ids(lines: list[str]) -> list[str]:
    """Name trace and span IDs by where they first appear. They are random in
    production; which span is whose parent is what has to agree."""
    names: dict[str, str] = {"0": "0", "-": "-", "": ""}

    def name(value: str) -> str:
        return names.setdefault(value.lstrip("0") or "0", f"S{len(names)}")

    def one(line: str) -> str:
        if line.startswith("span "):
            return re.sub(
                r"^(span .*? (?:INTERNAL|SERVER|CLIENT)) (\S+) (\S+)",
                lambda m: f"{m[1]} {name(m[2])} {name(m[3])}",
                line,
            )
        line = re.sub(r"\bspan=([0-9a-f]+)$", lambda m: "span=" + name(m[1]), line)
        return re.sub(
            r'("(?:trace|span)_id": ")([0-9a-f]+)"', lambda m: f'{m[1]}{name(m[2])}"', line
        )

    # Spans first: they carry both ends of every parent link.
    for line in lines:
        if line.startswith("span "):
            one(line)
    return [one(line) for line in lines]


async def serve(app, cases: dict, out: dict) -> None:
    import uvicorn

    config = uvicorn.Config(
        tap(app),
        host="127.0.0.1",
        port=0,
        loop="uvloop",
        http="httptools",
        lifespan="on",
        log_config=None,
        date_header=False,
        server_header=False,
    )
    server = uvicorn.Server(config)
    running = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    out["lifespan-start"] = journal[:]
    for name, steps in cases.items():
        journal.clear()
        if os.environ.get("WEB_LAYER_PROGRESS"):
            print("case", name, file=sys.stderr, flush=True)
        await asyncio.wait_for(run_case(server, port, steps), 60)
        # The port differs from run to run.
        lines = [normalise(line.replace(str(port), "PORT")) for line in journal]
        out[name] = number_ids(lines)
    journal.clear()
    server.should_exit = True
    await running
    out["lifespan-stop"] = journal[:]
    out["metric-samples"] = metric_samples()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stack", choices=("old", "new"), required=True)
    parser.add_argument("--app", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--plant", default="")
    parser.add_argument("--only", default="")
    args = parser.parse_args()

    use_stack(args.stack, args.plant)
    capture_logs()
    capture_metrics()
    import corpus
    from uvicorn.config import Config

    kind, _, rest = args.app.partition(":")
    if kind == "synthetic":
        import apps

        app, cases = apps.build(rest), corpus.synthetic()
    else:
        sys.path.insert(0, os.getcwd())
        import real

        app, cases = real.load(kind, rest)
    if args.only:
        cases = {k: v for k, v in cases.items() if k in args.only.split(",")}
    logging.getLogger().setLevel(logging.INFO)
    if args.trace:
        instrument(app)
    Config(app, loop="uvloop").setup_event_loop()
    out: dict = {}
    asyncio.run(serve(app, cases, out))
    Path(args.out).write_text(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    main()

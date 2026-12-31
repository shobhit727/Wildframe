"""Differences planted into the new stack. The harness must report every one."""

from __future__ import annotations


def header_moved() -> None:
    from wildframe_observability.middleware import CorrelationMiddleware

    original = CorrelationMiddleware.response_start

    def response_start(self, state, scope, message):
        original(self, state, scope, message)
        headers = message["headers"]
        headers[-2], headers[-1] = headers[-1], headers[-2]

    CorrelationMiddleware.response_start = response_start


def log_later() -> None:
    """The request line is written after the body instead of at the response start."""
    from wildframe_observability.middleware import RequestLoggingMiddleware
    from wildframe_web.layer import _Exchange

    write = RequestLoggingMiddleware.response_start
    held = []
    end = _Exchange._end_body

    def response_start(self, state, scope, message):
        held.append((self, state, scope, message))

    async def end_body(self):
        await end(self)
        while held:
            self._context.run(write, *held.pop())

    RequestLoggingMiddleware.response_start = response_start
    _Exchange._end_body = end_body


def context_leak() -> None:
    """The application runs in the layers' own context."""
    from wildframe_web import layer

    original = layer.copy_context

    class Shared:
        context = None

    def copy_context():
        if Shared.context is None:
            Shared.context = original()
            return Shared.context
        shared, Shared.context = Shared.context, None
        return shared

    layer.copy_context = copy_context


def metric_twice() -> None:
    from wildframe_observability import metrics

    original = metrics.MetricsMiddleware._record

    def record(self, state, scope, status_code):
        original(self, state, scope, status_code)
        metrics.REQUEST_COUNT.labels("GET", "unmatched", 200, self.service_name).inc()

    metrics.MetricsMiddleware._record = record


def ids_reset() -> None:
    """Request IDs reset when the request ends: the 500 handler would lose them."""
    from wildframe_observability.logging import correlation_id_var, request_id_var
    from wildframe_web.layer import Layer

    original = Layer.__call__

    async def call(self, scope, receive, send):
        try:
            await original(self, scope, receive, send)
        finally:
            request_id_var.set("")
            correlation_id_var.set("")

    Layer.__call__ = call


def no_terminator() -> None:
    """An application that fails mid-body no longer gets its body ended."""
    from wildframe_web.layer import _Exchange

    original = _Exchange.run

    async def run(self, app):
        async def guarded(scope, receive, send):
            try:
                await app(scope, receive, send)
            except ValueError:
                self._completed = True
                raise

        await original(self, guarded)

    _Exchange.run = run


def last_messages_merged() -> None:
    """The last chunk carries the end of the body: same bytes, one span less."""
    from wildframe_web.layer import _Exchange

    original = _Exchange.send

    async def send(self, message):
        if message["type"] == "http.response.body" and not message.get("more_body", False):
            self._completed = True
            await self._forward(message)
            self._sent = True
            return
        await original(self, message)

    _Exchange.send = send


# name -> whether it takes tracing to see it
PLANTS = {
    "header_moved": False,
    "log_later": False,
    "context_leak": False,
    "metric_twice": False,
    "ids_reset": False,
    "no_terminator": False,
    "last_messages_merged": True,
}


def apply(name: str) -> None:
    globals()[name]()

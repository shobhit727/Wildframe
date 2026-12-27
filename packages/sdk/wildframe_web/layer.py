"""One plain ASGI pass for a stack of layers that only look at a request and its response start.

The layers replace ``BaseHTTPMiddleware`` subclasses and keep what those did to
a request, because logs, traces and clients can see it:

* the application below runs in a context of its own, so a context variable it
  sets is not seen above, and one a layer set stays set after the request;
* a layer acts when the response *starts*, not when the body has been sent;
* every non-empty body chunk goes out with ``more_body=True`` and is followed by
  an empty last message (tracing makes one span per message);
* an application that fails after the response started still gets its body
  ended, and one that returns no response at all is an error;
* the application's ``receive`` skips empty request chunks, and answers
  ``http.disconnect`` once the response has been sent.

Layers that sit directly on one another are run by the outermost one in a single
pass. Each stays a middleware of its own in ``app.user_middleware``.
"""

from __future__ import annotations

import math
from contextvars import Context, copy_context
from typing import Any

import anyio
import anyio.lowlevel
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from wildframe_web.context import run_in_context


class Layer:
    """Base class of a layer. Subclasses override the three hooks."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        # Outermost first. The stack is built from the inside out, so a layer
        # below us already knows the layers below itself.
        self._layers: tuple[Layer, ...] = (self,)
        self._below = app
        if isinstance(app, Layer):
            self._layers += app._layers
            self._below = app._below

    # -- hooks ----------------------------------------------------------------

    def enter(self, scope: Scope) -> Any:
        """Called before the application. The result is passed to the other hooks."""
        return None

    def response_start(self, state: Any, scope: Scope, message: Message) -> None:
        """Called once, before ``message`` (``http.response.start``) is sent."""

    def failed(self, state: Any, scope: Scope) -> None:
        """Called when the request ends with an exception before a response started."""

    # -- the pass -------------------------------------------------------------

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        entered: list[tuple[Layer, Any]] = []
        exchange = _Exchange(scope, receive, send, entered)
        try:
            for layer in self._layers:
                entered.append((layer, layer.enter(scope)))
            await exchange.run(self._below)
        except BaseException:
            if not exchange.started:
                for layer, state in reversed(entered):
                    layer.failed(state, scope)
            raise


class _Exchange:
    """``receive`` and ``send`` of the application for one request."""

    __slots__ = (
        "_scope",
        "_receive",
        "_send",
        "_entered",
        "_context",
        "started",
        "_body_read",
        "_disconnected",
        "_completed",
        "_sent",
        "_broken",
        "_receiving",
        "_listening",
        "_received",
    )

    def __init__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        entered: list[tuple[Layer, Any]],
    ) -> None:
        self._scope = scope
        self._receive = receive
        self._send = send
        self._entered = entered
        self._context: Context
        self.started = False
        self._body_read = False  # the application has the whole request body
        self._disconnected = False  # the application was told the client left
        self._completed = False  # the application sent its last body message
        self._sent = False  # that message has gone out
        self._broken = False  # sending failed, so nothing more may be sent
        self._receiving = False  # the application is inside ``receive``
        self._received: anyio.Event | None = None  # set when it leaves it
        self._listening = False  # that call has reached the server

    async def run(self, app: ASGIApp) -> None:
        # What the layers set while entering is in both copies. ``_context`` is
        # where the layers log and where we send from; the application gets its
        # own, so nothing it sets reaches either.
        self._context = copy_context()
        error: Exception | None = None
        try:
            await run_in_context(app(self._scope, self.receive, self.send), copy_context())
            if not self.started:
                raise RuntimeError("No response returned.")
        except Exception as exc:
            if not self.started:
                # The exception chain in the log stays what call_next made it.
                raise exc from (exc.__cause__ or exc.__context__)
            error = exc
        # Outside the ``except``: if ending the body fails too, that failure
        # surfaces on its own, not chained to the application's.
        await self._end_body()
        if error is not None:
            raise error

    async def _end_body(self) -> None:
        if not self._completed and not self._broken:
            self._completed = True
            await self._forward({"type": "http.response.body", "body": b"", "more_body": False})
            self._sent = True

    async def _forward(self, message: Message) -> None:
        try:
            await run_in_context(self._send(message), self._context)
        except BaseException:
            self._broken = True
            raise

    async def send(self, message: Message) -> None:
        if self._completed:
            return
        kind = message["type"]
        if not self.started:
            if kind == "http.response.debug":
                await self._forward(message)
                return
            assert kind == "http.response.start", f"Unexpected message: {message}"
            start = {"type": kind, "status": message["status"], "headers": message["headers"]}
            self._context.run(self._response_start, start)
            self.started = True
            await self._forward(start)
        elif kind == "http.response.pathsend":
            self._completed = True
            await self._forward(message)
            self._sent = True
        else:
            assert kind == "http.response.body", f"Unexpected message: {message}"
            body = message.get("body", b"")
            if body:
                await self._forward(
                    {"type": "http.response.body", "body": body, "more_body": True}
                )
            if not message.get("more_body", False):
                await self._finish()

    async def _finish(self) -> None:
        """End the body at the application's request."""
        # A listener that is about to wait for the client gets there first, so
        # that it hears of the end before a pipelined request starts.
        while self._receiving and not self._listening:
            await anyio.lowlevel.checkpoint()
        await self._end_body()
        # Someone still listens for the client: it hears that the response is
        # over before the application carries on.
        if self._receiving:
            self._received = anyio.Event()
            await self._received.wait()

    def _response_start(self, message: Message) -> None:
        for layer, state in reversed(self._entered):
            layer.response_start(state, self._scope, message)

    async def receive(self) -> Message:
        if self._sent or self._disconnected:
            return {"type": "http.disconnect"}
        self._receiving = True
        try:
            # Waiting for the client to leave: let others run first, so a waiter
            # that is about to be cancelled never reaches the server, as before.
            # A caller that is cancelled already (``is_disconnected()``) does.
            # Two turns: a failing sibling task needs one to end and one to
            # cancel its group.
            if self._body_read and anyio.current_effective_deadline() != -math.inf:
                await anyio.lowlevel.checkpoint()
                await anyio.lowlevel.checkpoint()
            self._listening = True
            message = await self._read()
        finally:
            self._receiving = self._listening = False
            if self._received is not None:
                self._received.set()
        # A caller that is already cancelled (``request.is_disconnected()``)
        # gets nothing, although the server's message has been taken.
        await anyio.lowlevel.checkpoint_if_cancelled()
        return message

    async def _read(self) -> Message:
        message = await self._receive()
        if self._body_read:
            if self._sent:
                return {"type": "http.disconnect"}
            if message["type"] != "http.disconnect":
                raise RuntimeError(f"Unexpected message received: {message['type']}")
            self._disconnected = True
            return message
        while True:
            if self._sent:
                return {"type": "http.disconnect"}
            if message["type"] == "http.disconnect":
                self._disconnected = True
                return {"type": "http.disconnect"}
            if message["type"] == "http.request":
                body = message.get("body", b"")
                more_body = message.get("more_body", False)
                if body or not more_body:
                    self._body_read = not more_body
                    return {"type": "http.request", "body": body, "more_body": more_body}
            message = await self._receive()

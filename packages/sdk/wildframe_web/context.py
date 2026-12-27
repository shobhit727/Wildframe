"""Run a coroutine in a context of its own, without creating a task for it."""

from __future__ import annotations

from collections.abc import Awaitable, Generator
from contextvars import Context
from typing import Any


class run_in_context:
    """``await run_in_context(awaitable, context)``.

    Every step of ``awaitable`` runs inside ``context``: context variables it
    reads come from there and those it sets stay there. This is the isolation a
    child task gives, without the task, its scheduling or its cancel scopes.
    """

    __slots__ = ("_awaitable", "_context")

    def __init__(self, awaitable: Awaitable[Any], context: Context) -> None:
        self._awaitable = awaitable
        self._context = context

    def __await__(self) -> Generator[Any, Any, Any]:
        run = self._context.run
        steps: Any = self._awaitable.__await__()
        value: Any = None
        error: BaseException | None = None
        while True:
            try:
                if error is None:
                    signal = run(steps.send, value)
                else:
                    pending, error = error, None
                    signal = run(steps.throw, pending)
            except StopIteration as stop:
                return stop.value
            try:
                value = yield signal
            except BaseException as exc:  # handed to the awaitable, as `await` does
                error = exc

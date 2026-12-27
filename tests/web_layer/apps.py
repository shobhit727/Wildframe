"""The synthetic application: one route for every case of the corpus.

It has no middleware of its own unless a variant asks for one, so nothing hides
a difference between the old classes and the new layer.
"""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
from contextlib import asynccontextmanager
from contextvars import ContextVar

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from wildframe_observability.logging import get_correlation_id, get_request_id, set_request_id
from wildframe_observability.wire import wire_observability

log = logging.getLogger("synthetic")
own_var: ContextVar[str] = ContextVar("own_var", default="")


def probe(where: str) -> None:
    log.info("probe %s own=%s rid=%s", where, own_var.get(), get_request_id())


def build(variant: str) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        log.info("startup")
        yield
        log.info("shutdown")

    app = FastAPI(lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["https://ok.example"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    if variant == "inner":  # as the services do today: a function middleware below ours

        @app.middleware("http")
        async def inner(request: Request, call_next):
            own_var.set("set-by-inner-middleware")
            response = await call_next(request)
            response.headers["x-inner"] = own_var.get()
            return response

    wire_observability(app, "Synthetic", trust_inbound_request_id=variant != "edge")

    if variant == "outer":  # as the gateway does today: one above ours

        @app.middleware("http")
        async def outer(request: Request, call_next):
            probe("outer-before")
            if request.url.path == "/shutting-down":
                return Response("Service shutting down", 503, {"Retry-After": "5"})
            response = await call_next(request)
            probe("outer-after")
            return response

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        log.exception("Unhandled exception: %s", exc)
        probe("handler")
        return JSONResponse({"correlation_id": get_correlation_id()}, status_code=500)

    @app.get("/json")
    async def json_route():
        probe("endpoint")
        return {"ok": True, "text": "héllo"}

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.get("/items/{item_id}")
    async def item(item_id: int):
        return {"item": item_id}

    @app.api_route("/head", methods=["GET", "HEAD"])
    async def head():
        return Response("0123456789", media_type="text/plain")

    @app.post("/echo")
    async def echo(request: Request):
        body = await request.body()
        return Response(body, media_type="application/octet-stream")

    @app.post("/chunks")
    async def chunks(request: Request):
        seen = []
        async for chunk in request.stream():
            seen.append(len(chunk))
        return {"sizes": [n for n in seen if n], "total": sum(seen)}

    @app.post("/ignore-body")
    async def ignore_body():
        return {"ignored": True}

    @app.post("/read-after-body")
    async def read_after_body(request: Request):
        await request.body()
        waiter = asyncio.ensure_future(request.receive())
        await asyncio.sleep(0.02)
        done = waiter.done()
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)
        return {"done": done}

    @app.get("/limit/{code}")
    async def limit(code: int):
        raise HTTPException(code, detail=f"code {code}", headers={"Retry-After": "3"})

    @app.get("/status/{code}")
    async def status_code(code: int):
        return Response(status_code=code)

    @app.get("/stream")
    async def stream():
        async def gen():
            for part in (b"one", b"", b"two", "thrée".encode()):
                yield part

        return StreamingResponse(gen(), media_type="text/plain")

    @app.get("/stream-log")
    async def stream_log():
        async def gen():
            yield b"a"
            await asyncio.sleep(0.02)
            probe("mid-stream")
            yield b"b"

        return StreamingResponse(gen(), media_type="text/plain")

    @app.get("/stream-fail")
    async def stream_fail():
        async def gen():
            yield b"a"
            raise ValueError("failed mid stream")

        return StreamingResponse(gen(), media_type="text/plain")

    @app.get("/stream-fail-length")
    async def stream_fail_length():
        async def gen():
            yield b"a"
            raise ValueError("failed mid stream")

        return StreamingResponse(gen(), headers={"content-length": "10"})

    @app.get("/stream-endless")
    async def stream_endless():
        async def gen():
            try:
                while True:
                    yield b"x" * 1024
                    await asyncio.sleep(0.01)
            finally:
                probe("endless-closed")

        return StreamingResponse(gen(), media_type="text/plain")

    @app.get("/big")
    async def big():
        return Response(b"z" * 3_000_000)

    @app.get("/boom")
    async def boom():
        own_var.set("set-by-endpoint")
        raise ValueError("boom")

    @app.get("/boom-chain")
    async def boom_chain():
        try:
            {}["missing"]
        except KeyError:
            raise RuntimeError("while handling")

    @app.get("/context")
    async def context():
        own_var.set("set-by-endpoint")
        set_request_id("overwritten-by-endpoint")
        return {"ok": True}

    @app.get("/slow")
    async def slow(request: Request):
        await asyncio.sleep(0.1)
        probe("slow-done")
        return {"gone": await request.is_disconnected()}

    @app.post("/slow-read")
    async def slow_read(request: Request):
        body = await request.body()
        return {"n": len(body)}

    @app.get("/background")
    async def background(tasks: BackgroundTasks, request: Request):
        async def later():
            await asyncio.sleep(0.02)
            probe("background")
            log.info("background receive %s", (await request.receive())["type"])

        tasks.add_task(later)
        return {"ok": True}

    @app.get("/background-fail")
    async def background_fail(tasks: BackgroundTasks):
        async def later():
            raise ValueError("background failed")

        tasks.add_task(later)
        return {"ok": True}

    @app.get("/dup-headers")
    async def dup_headers():
        response = Response("dup")
        response.headers.append("x-request-id", "from-app-1")
        response.headers.append("X-Other", "1")
        response.headers.append("x-request-id", "from-app-2")
        response.headers.append("x-other", "2")
        response.set_cookie("a", "1")
        response.set_cookie("b", "2")
        return response

    handle, path = tempfile.mkstemp()
    os.write(handle, b"0123456789" * 100)
    os.close(handle)
    os.utime(path, (1_700_000_000, 1_700_000_000))

    @app.get("/file")
    async def file():
        return FileResponse(path, media_type="application/octet-stream", headers={"etag": '"e"'})

    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        await websocket.accept()
        await websocket.send_text(f"hello rid={get_request_id()}")
        await websocket.close()

    async def raw(scope, receive, send):
        start = {"type": "http.response.start", "status": 200, "headers": []}
        which = scope["path"].rsplit("/", 1)[1]
        if which == "nothing":
            return
        await send(start)
        if which == "unfinished":
            await send({"type": "http.response.body", "body": b"part", "more_body": True})
            return
        await send({"type": "http.response.body", "body": b"whole"})
        if which == "extra":
            await send({"type": "http.response.body", "body": b"extra"})
            probe("after-extra")

    app.mount("/raw", raw)
    return app

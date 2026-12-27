"""A service must not close an idle connection the gateway still means to reuse.

The server runs with the keep-alive the production image starts gunicorn with
(its uvicorn worker passes it on as ``timeout_keep_alive``), the client is the
gateway's own, and a proxy delays what the server sends, as a network does. A
request sent while the server's close is still on the way fails with
``RemoteProtocolError``, which the gateway answers with 502.
"""

import asyncio
import contextlib
import re
from pathlib import Path

import pytest
import uvicorn

from app import middleware

DOCKERFILE = Path(__file__).resolve().parents[2] / "content-service" / "Dockerfile"
GUNICORN_DEFAULT_KEEPALIVE = 2
DELAY = 0.6
# Just after gunicorn's default close, before word of it has reached the client.
IDLE = GUNICORN_DEFAULT_KEEPALIVE - DELAY + 0.3


def _production_keepalive() -> int:
    command = DOCKERFILE.read_text().split('CMD ["gunicorn"')[-1]
    found = re.search(r'"--keep-alive",\s*"(\d+)"', command)
    return int(found.group(1)) if found else GUNICORN_DEFAULT_KEEPALIVE


async def _app(scope, receive, send):
    if scope["type"] != "http":
        return
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


async def _pipe(reader, writer, delay):
    queue: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_running_loop()

    async def read():
        while True:
            try:
                data = await reader.read(65536)
            except OSError:
                data = b""
            queue.put_nowait((loop.time() + delay, data))
            if not data:
                return

    reading = asyncio.create_task(read())
    while True:
        due, data = await queue.get()
        await asyncio.sleep(max(0.0, due - loop.time()))
        if not data:
            break
        with contextlib.suppress(OSError):
            writer.write(data)
            await writer.drain()
    writer.close()
    await reading


@pytest.mark.asyncio
async def test_gateway_can_reuse_a_connection_after_the_default_keepalive():
    server = uvicorn.Server(
        uvicorn.Config(
            _app,
            host="127.0.0.1",
            port=0,
            log_config=None,
            lifespan="off",
            timeout_keep_alive=_production_keepalive(),
        )
    )
    serving = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    pipes: list[asyncio.Task] = []

    async def accept(client_reader, client_writer):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        pipes.append(asyncio.create_task(_pipe(client_reader, writer, 0)))
        pipes.append(asyncio.create_task(_pipe(reader, client_writer, DELAY)))

    proxy = await asyncio.start_server(accept, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{proxy.sockets[0].getsockname()[1]}/"
    try:
        async with middleware.shared_client_lifespan():
            assert (await middleware._shared_client.get(url)).status_code == 200
            await asyncio.sleep(IDLE)
            assert (await middleware._shared_client.get(url)).status_code == 200
    finally:
        proxy.close()
        for pipe in pipes:
            pipe.cancel()
        server.should_exit = True
        await serving

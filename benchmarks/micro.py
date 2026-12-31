"""Micro-benchmarks of the shared code, run in one service's environment.

    python benchmarks/micro.py     # writes <BENCH_STATE>/micro.json

Median of 7 batches, microseconds per operation, wall and CPU.
"""

import json
import subprocess

import stack

CODE = r"""
import asyncio, io, json, logging, os, statistics, time, uuid
import httpx, jwt
from app.core.settings import settings
from app.security import PasswordManager
from wildframe_auth import verifier, revocation
from wildframe_events.event import DomainEvent
from wildframe_events.publisher import KafkaEventPublisher
from wildframe_events.topics import Topic
from wildframe_observability.logging import JSONFormatter
from cryptography.hazmat.primitives import serialization

out = {}

async def measure(name, op, n):
    wall, cpu = [], []
    for _ in range(7):
        w, c = time.perf_counter(), time.process_time()
        for _ in range(n):
            r = op()
            if asyncio.iscoroutine(r):
                await r
        wall.append((time.perf_counter() - w) / n * 1e6)
        cpu.append((time.process_time() - c) / n * 1e6)
    out[name] = {"wall_us": round(statistics.median(wall), 1), "cpu_us": round(statistics.median(cpu), 1),
                 "wall_min": round(min(wall), 1), "wall_max": round(max(wall), 1)}

async def main():
    pem = os.environ["JWT_PRIVATE_KEY"]
    key = serialization.load_pem_private_key(pem.encode(), None)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid="k1", use="sig", alg="RS256")
    jwks = {"keys": [jwk]}
    now = int(time.time())
    claims = {"sub": str(uuid.uuid4()), "type": "access", "iat": now, "exp": now + 900,
              "iss": "wildframe-auth", "aud": "wildframe-api", "sid": uuid.uuid4().hex, "av": 1}
    token = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})
    await measure("load_private_key_pem", lambda: serialization.load_pem_private_key(pem.encode(), None), 10)
    await measure("jwt_sign_rs256_pem_string", lambda: jwt.encode(claims, pem, algorithm="RS256", headers={"kid": "k1"}), 10)
    await measure("jwt_sign_rs256", lambda: jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"}), 100)
    await measure("jwt_verify_rs256", lambda: verifier.verify_token(token, jwks, "wildframe-api", "wildframe-auth"), 500)
    await measure("revocation_check", lambda: revocation.is_revoked(token, claims["sid"]), 500)
    logger = logging.getLogger("bench")
    logger.propagate = False
    handler = logging.StreamHandler(io.StringIO())
    handler.setFormatter(JSONFormatter("bench"))
    logger.addHandler(handler)
    await measure("log_line_json", lambda: logger.warning("request done %s", 200, extra={"user_id": "x", "path": "/a"}), 2000)
    await measure("httpx_client_new_and_close", lambda: new_client(), 20)
    hashed = PasswordManager().hash_password("Bench-Passw0rd!2026")
    await measure("bcrypt_verify", lambda: PasswordManager.verify_password("Bench-Passw0rd!2026", hashed), 3)
    publisher = KafkaEventPublisher(bootstrap_servers=settings.KAFKA_BOOTSTRAP_SERVERS)
    event = lambda: DomainEvent(topic=Topic.USER_REGISTERED, key="k", payload={"user_id": "x"}, producer="bench")
    await publisher.publish(event())
    await measure("event_publish_acked", lambda: publisher.publish(event()), 50)
    await publisher.close()
    print(json.dumps(out))

async def new_client():
    async with httpx.AsyncClient(timeout=2.0):
        pass

asyncio.run(main())
"""


def main():
    done = subprocess.run(
        [stack.python("auth-service"), "-c", CODE],
        cwd=stack.REPO / "services/auth-service",
        env=stack.process_env("auth-service"),
        capture_output=True,
        text=True,
    )
    if done.returncode:
        raise SystemExit(done.stderr[-2000:])
    result = json.loads(done.stdout.strip().splitlines()[-1])
    (stack.STATE / "micro.json").write_text(json.dumps(result, indent=1))
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()

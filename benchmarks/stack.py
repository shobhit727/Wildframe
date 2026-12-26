"""A private Wildframe stack for measuring: own containers, ports and databases.

    python benchmarks/stack.py infra            # speed-pg, -redis, -es, -kafka
    python benchmarks/stack.py schemas          # alembic upgrade head per service
    python benchmarks/stack.py check [svc...]   # imports come from this checkout
    python benchmarks/stack.py up [svc...] | stop [svc...] | down

Services start with the production command: gunicorn, 4 UvicornWorker (uvloop and
httptools when installed), access log to stdout. BENCH_PROFILE=1 starts one uvicorn
on the asyncio loop instead, so that py-spy shows Python frames for the event loop.
Service names resolve through a private /etc/hosts (needs root; nothing on the host
is edited).

Environment: BENCH_REPO (checkout to run, default: this one), BENCH_VENVS
(<dir>/<service>/.venv, default: <repo>/services), BENCH_STATE (keys, logs, pids),
BENCH_PROD_DEPS (directory with gunicorn==23.0.0 as in the Dockerfiles, if the
venvs lack it).
"""

import os
import re
import signal
import subprocess
import sys
import time
import urllib.request
import ssl
from pathlib import Path

import yaml

REPO = Path(os.environ.get("BENCH_REPO", Path(__file__).resolve().parents[1]))
VENVS = Path(os.environ.get("BENCH_VENVS", REPO / "services"))
STATE = Path(os.environ.get("BENCH_STATE", "/tmp/wf-bench"))
PROD_DEPS = os.environ.get("BENCH_PROD_DEPS", "")
PROFILE = os.environ.get("BENCH_PROFILE") == "1"
WORKERS = 1 if PROFILE else 4

PG_PORT, REDIS_PORT, ES_PORT, KAFKA_PORT, GATEWAY_PORT = 55771, 56771, 59271, 59771, 8743
PG_PASSWORD = "wildframe_dev_password"
WEB_PORT = 3743
GATEWAY = f"https://localhost:{GATEWAY_PORT}"

SERVICES = (
    "api-gateway auth-service user-service content-service streaming-service search-service "
    "admin-service recommendation-service billing-service analytics-service "
    "notification-service media-pipeline creators-service moderation-service uploads-service"
).split()
# What the measured routes need; the other services are only started for start-up cost.
CORE = SERVICES[:6] + ["recommendation-service", "billing-service", "creators-service"]
SHARED_PORTS = re.compile(r":(55432|56379|9092|29092|9200|1025|4317)\b")


def ip(service):
    return f"127.20.0.{SERVICES.index(service) + 1}"


def url(service):
    return GATEWAY if service == "api-gateway" else f"http://{ip(service)}:8000"


def sh(*args, **kw):
    return subprocess.run(args, check=True, capture_output=True, text=True, **kw).stdout


def psql(db, sql):
    done = subprocess.run(
        ["docker", "exec", "-i", "speed-pg", "psql", "-v", "ON_ERROR_STOP=1", "-qtAX", "-F", "\t",
         "-U", "wildframe", "-d", db], input=sql, capture_output=True, text=True,
    )  # fmt: skip
    if done.returncode:
        raise RuntimeError(f"{db}: {done.stderr[:500]}")
    return done.stdout


def service_env(service):
    compose = yaml.safe_load((REPO / "deployments/docker-compose.dev.yml").read_text())
    env = compose["services"][service].get("environment", {})
    if isinstance(env, list):
        env = dict(e.split("=", 1) for e in env)
    out = {}
    for key, value in env.items():
        value = re.sub(
            r"\$\{(\w+)(?::-([^}]*))?\}",
            lambda m: os.environ.get(m[1], m[2] or ""),
            str(value),
        )
        value = value.replace("@postgres:5432", f"@127.0.0.1:{PG_PORT}")
        value = value.replace("redis://redis:6379", f"redis://127.0.0.1:{REDIS_PORT}")
        value = value.replace("kafka:29092", f"127.0.0.1:{KAFKA_PORT}")
        value = value.replace("http://elasticsearch:9200", f"http://127.0.0.1:{ES_PORT}")
        out[key] = value
    # Own infrastructure; no trace exporter; rate limiters stay on with high values.
    if "KAFKA_BOOTSTRAP_SERVERS" in out:
        out["KAFKA_SECURITY_PROTOCOL"] = "PLAINTEXT"
    out.update(JAEGER_ENABLED="false", OTEL_SDK_DISABLED="true", SMTP_HOST="127.0.0.1")
    out["LOG_LEVEL"] = "INFO"  # as in production; the dev compose file says DEBUG
    out.update(SMTP_PORT="1", OTEL_EXPORTER_OTLP_ENDPOINT="")
    for name in (
        "RATE_LIMIT_AUTH RATE_LIMIT_DEFAULT RATE_LIMIT_SEARCH RATE_LIMIT_BURST_AUTH "
        "RATE_LIMIT_BURST_DEFAULT RATE_LIMIT_BURST_SEARCH REGISTRATION_RATE_LIMIT_ATTEMPTS "
        "LOGIN_RATE_LIMIT_ATTEMPTS"
    ).split():
        out[name] = "10000000"
    if service == "api-gateway":
        out["CORS_ALLOWED_ORIGINS"] = f'["https://localhost:{WEB_PORT}"]'
    if service == "auth-service":
        out["JWT_PRIVATE_KEY"] = (STATE / "jwt.pem").read_text()
    if service == "billing-service" and os.environ.get("BENCH_RECONCILE") != "1":
        # The Stripe reconciliation would call api.stripe.com and work through every
        # seeded subscription during the timings. Its cost is measured on its own.
        out["CANCELLATION_RECONCILE_INTERVAL_SECONDS"] = "0"
    for key, value in out.items():
        if SHARED_PORTS.search(value):
            raise SystemExit(f"{service}: {key} points at a port of the shared stack")
    return out


def process_env(service):
    sdk = REPO / "packages/sdk"
    path = [sdk / "wildframe_auth", sdk / "wildframe_compliance", sdk]
    path.append(REPO / "services" / service)
    if PROD_DEPS:
        path.append(Path(PROD_DEPS))
    base = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
    base.update(
        PYTHONPATH=":".join(map(str, path)),
        PYTHONPYCACHEPREFIX=str(STATE / "pycache"),
        PYTHONUNBUFFERED="1",
    )
    return base | service_env(service)


def python(service):
    return str(VENVS / service / ".venv/bin/python")


def prepare():
    for sub in ("logs", "pids", "pycache"):
        (STATE / sub).mkdir(parents=True, exist_ok=True)
    if not (STATE / "jwt.pem").exists():
        sh("openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048",
           "-out", str(STATE / "jwt.pem"))  # fmt: skip
    hosts = "".join(f"{ip(s)} {s}\n" for s in SERVICES)
    (STATE / "hosts").write_text(Path("/etc/hosts").read_text() + hosts)
    if not (REPO / "apps/web/certificates/localhost.pem").exists():
        sh("bash", str(REPO / "scripts/generate-dev-certs.sh"))


def container(name, *args):
    existing = sh("docker", "ps", "-a", "--format", "{{.Names}}").split()
    if name not in existing:
        sh("docker", "run", "-d", "--name", name, *args)
    else:
        sh("docker", "start", name)


def wait(what, probe, seconds=180):
    for _ in range(seconds):
        try:
            probe()
            return
        except Exception:  # noqa: BLE001 - anything means "not ready yet"
            time.sleep(1)
    raise SystemExit(f"{what} not ready after {seconds}s")


def infra():
    container(
        "speed-pg", "-p", f"127.0.0.1:{PG_PORT}:5432", "-e", "POSTGRES_DB=wildframe_db",
        "-e", "POSTGRES_USER=wildframe", "-e", f"POSTGRES_PASSWORD={PG_PASSWORD}",
        "-v", f"{REPO}/infrastructure/database/init-databases.sql:/docker-entrypoint-initdb.d/1.sql:ro",
        "postgres:15", "-c", "shared_preload_libraries=pg_stat_statements",
        "-c", "pg_stat_statements.track=all", "-c", "max_connections=200",
    )  # fmt: skip
    container("speed-redis", "-p", f"127.0.0.1:{REDIS_PORT}:6379", "redis:7-alpine")
    container(
        "speed-es", "-p", f"127.0.0.1:{ES_PORT}:9200", "-e", "discovery.type=single-node",
        "-e", "xpack.security.enabled=false", "-e", "ES_JAVA_OPTS=-Xms512m -Xmx512m",
        "elasticsearch:8.9.2",
    )  # fmt: skip
    broker = {
        "NODE_ID": "1",
        "PROCESS_ROLES": "broker,controller",
        "CONTROLLER_QUORUM_VOTERS": "1@localhost:9093",
        "CONTROLLER_LISTENER_NAMES": "CONTROLLER",
        "LISTENERS": f"PLAINTEXT://:{KAFKA_PORT},CONTROLLER://:9093",
        "ADVERTISED_LISTENERS": f"PLAINTEXT://127.0.0.1:{KAFKA_PORT}",
        "LISTENER_SECURITY_PROTOCOL_MAP": "CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT",
        "OFFSETS_TOPIC_REPLICATION_FACTOR": "1",
        "AUTO_CREATE_TOPICS_ENABLE": "true",
        "HEAP_OPTS": "-Xms256m -Xmx512m",
    }
    env = [a for k, v in broker.items() for a in ("-e", f"KAFKA_{k}={v}")]
    container(
        "speed-kafka", "-p", f"127.0.0.1:{KAFKA_PORT}:{KAFKA_PORT}", *env,
        "-e", "CLUSTER_ID=MkU3OEVBNTcwNTJENDM2Qk", "confluentinc/cp-kafka:7.5.0",
    )  # fmt: skip
    wait("postgres", lambda: psql("auth_db", "select 1"))
    psql("wildframe_db", "create extension if not exists pg_stat_statements")
    wait("redis", lambda: sh("docker", "exec", "speed-redis", "redis-cli", "ping"))
    wait("elasticsearch", lambda: urllib.request.urlopen(f"http://127.0.0.1:{ES_PORT}", timeout=2))


def schemas(services):
    for s in services:
        if (REPO / "services" / s / "alembic.ini").exists():
            # Some older venvs lack alembic; auth-service's has it.
            runner = python(s)
            if not list((VENVS / s / ".venv/lib").glob("*/site-packages/alembic")):
                runner = python("auth-service")
            sh(runner, "-m", "alembic", "upgrade", "head",
               cwd=REPO / "services" / s, env=process_env(s))  # fmt: skip
            print("schema", s)


def check(services):
    code = (
        "import sys, app.main\n"
        f"root = {str(REPO)!r}\n"
        "bad = sorted(m.__file__ for n, m in list(sys.modules.items()) "
        "if n.split('.')[0].startswith(('wildframe', 'app')) and getattr(m, '__file__', None) "
        "and not m.__file__.startswith(root))\n"
        "sys.exit('\\n'.join(bad) if bad else 0)\n"
    )
    for s in services:
        sh(python(s), "-c", code, cwd=REPO / "services" / s, env=process_env(s))
        print("imports ok", s)


def healthy(service):
    context = ssl._create_unverified_context() if service == "api-gateway" else None
    urllib.request.urlopen(f"{url(service)}/health", timeout=2, context=context).read()


def pid(service):
    path = STATE / "pids" / service
    if not path.exists():
        return None
    number = int(path.read_text())
    # A recycled pid must not be mistaken (or killed) for ours.
    try:
        cwd = os.readlink(f"/proc/{number}/cwd")
    except OSError:
        return None
    return number if cwd == str(REPO / "services" / service) else None


def command(service):
    certs = REPO / "apps/web/certificates"
    gateway = service == "api-gateway"
    host, port = ("127.0.0.1", GATEWAY_PORT) if gateway else (ip(service), 8000)
    key, cert = certs / "localhost-key.pem", certs / "localhost.pem"
    if PROFILE:
        args = [python(service), "-m", "uvicorn", "app.main:app", "--loop", "asyncio"]
        args += ["--host", host, "--port", str(port)]
        if gateway:
            args += ["--ssl-keyfile", str(key), "--ssl-certfile", str(cert)]
    else:  # the CMD of the service's Dockerfile
        args = [python(service), "-m", "gunicorn", "--workers", str(WORKERS)]
        args += ["--worker-class", "uvicorn.workers.UvicornWorker", "--bind", f"{host}:{port}"]
        args += ["--access-logfile", "-", "--error-logfile", "-", "--log-level", "info"]
        if gateway:  # in production the load balancer ends TLS; browsers here need it
            args += ["--keyfile", str(key), "--certfile", str(cert)]
        args.append("app.main:app")
    mount = 'mount --bind "$0" /etc/hosts && exec "$@"'
    return ["unshare", "-m", "--propagation", "private", "sh", "-c", mount, str(STATE / "hosts"), *args]


def start(service, wait_ready=True):
    if pid(service):
        return
    log = open(STATE / "logs" / f"{service}.log", "a")  # noqa: SIM115
    proc = subprocess.Popen(
        command(service), cwd=REPO / "services" / service, env=process_env(service),
        stdout=log, stderr=log, start_new_session=True,
    )  # fmt: skip
    (STATE / "pids" / service).write_text(str(proc.pid))
    if wait_ready:
        wait(service, lambda: ready(service), 420)
        print("up", service, proc.pid)


def processes(service):
    """The server process and its workers."""
    master = pid(service)
    if not master:
        return []
    children = Path(f"/proc/{master}/task/{master}/children").read_text().split()
    return [master, *map(int, children)]


def ready(service):
    healthy(service)
    if WORKERS > 1:
        # /health answers as soon as one worker is up; wait for all four.
        log = (STATE / "logs" / f"{service}.log").read_text(errors="replace")
        booted = log.rsplit("Starting gunicorn", 1)[-1].count("Application startup complete")
        if booted < WORKERS:
            raise OSError(f"{booted} workers ready")


def stop(service):
    number = pid(service)
    if number:
        os.killpg(number, signal.SIGTERM)
        for _ in range(100):
            if not pid(service):
                break
            time.sleep(0.1)
        else:
            os.killpg(number, signal.SIGKILL)
    (STATE / "pids" / service).unlink(missing_ok=True)


def main():
    command, names = sys.argv[1], sys.argv[2:]
    prepare()
    if command == "infra":
        infra()
    elif command == "schemas":
        schemas(names or SERVICES)
    elif command == "check":
        check(names or SERVICES)
    elif command == "up":
        for s in names or CORE:
            start(s)
    elif command in ("stop", "down"):
        for s in names or SERVICES:
            stop(s)
        if command == "down":
            subprocess.run(
                ["docker", "rm", "-f", "-v", "speed-pg", "speed-redis", "speed-es", "speed-kafka"],
                check=False,
            )
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()

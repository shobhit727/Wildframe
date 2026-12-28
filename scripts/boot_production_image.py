#!/usr/bin/env python3
"""Start one production image the way the chart starts it and wait for /health.

The container gets what the pod gets from the chart with the production values:
user, read-only root filesystem, the chart's writable mounts, dropped
capabilities, memory and CPU limit and environment. Secrets are random dummies.
PostgreSQL and Redis are started under the host names the values give; the
network has no way out. Kafka and Elasticsearch are absent, which a service
must survive at start.

Usage: boot_production_image.py SERVICE IMAGE (needs docker, helm, openssl, PyYAML)
"""

from __future__ import annotations

import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "infrastructure" / "helm" / "wildframe"
VALUES = ROOT / "infrastructure" / "helm" / "values-production.yaml"
# The same pinned images and sources as scripts/ci/start_test_containers.sh:
# any one registry may refuse an anonymous pull.
SOURCES = ("public.ecr.aws/docker/library", "docker.io/library", "mirror.gcr.io/library")
POSTGRES = "postgres:15@sha256:dc4093953f104054d485ef4829eb20b7e72d7aec8851de75408333d4002f9dcd"
REDIS = "redis:7-alpine@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe"
# The startup probe's budget: 30 tries, 5 seconds apart.
TIMEOUT_SECONDS = 150


def docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], check=check, capture_output=True, text=True)


def pull(image: str) -> str:
    """Pull ``image`` from the first registry that answers; returns that reference."""
    for source in SOURCES * 2:
        reference = f"{source}/{image}"
        if docker("pull", reference, check=False).returncode == 0:
            return reference
        time.sleep(2)
    raise SystemExit(f"could not pull {image} from any registry")


def deployment(service: str) -> tuple[dict, dict]:
    """The service's pod spec and the chart values it was rendered from."""
    rendered = subprocess.run(
        ["helm", "template", "wildframe", str(CHART), "-f", str(VALUES)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    for doc in yaml.safe_load_all(rendered):
        if doc and doc["kind"] == "Deployment" and doc["metadata"]["name"] == service:
            return doc["spec"]["template"]["spec"], yaml.safe_load(VALUES.read_text())
    raise SystemExit(f"the chart renders no Deployment named {service}")


def dummy_secrets() -> dict[str, str]:
    """A random value, valid in form, for every key the chart reads from a Secret."""
    private_key = subprocess.run(
        ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return {
        "JWT_PRIVATE_KEY": private_key,
        "STRIPE_API_KEY": "sk_live_" + secrets.token_hex(24),
        "STRIPE_WEBHOOK_SECRET": "whsec_" + secrets.token_hex(24),
    }


def environment(container: dict, redis_host: str) -> dict[str, str]:
    made = dummy_secrets()
    env: dict[str, str] = {}
    for item in container.get("env", []):
        name = item["name"]
        if "valueFrom" in item:
            key = item["valueFrom"]["secretKeyRef"]["key"]
            if key == "REDIS_URL":
                made[key] = f"redis://{redis_host}:6379/0"
            env[name] = made.setdefault(key, secrets.token_hex(32))
        else:
            # Kubernetes expands $(NAME) from the variables defined before.
            env[name] = re.sub(
                r"\$\((\w+)\)", lambda m: env.get(m[1], m[0]), str(item.get("value", ""))
            )
    return env


def mebibytes(quantity: str) -> int:
    number, unit = re.fullmatch(r"(\d+)(Mi|Gi)", quantity).groups()
    return int(number) * (1024 if unit == "Gi" else 1)


def cpus(quantity: str) -> float:
    return int(quantity[:-1]) / 1000 if quantity.endswith("m") else float(quantity)


def run_options(pod: dict) -> list[str]:
    container = pod["containers"][0]
    limits = container["resources"]["limits"]
    memory = f"{mebibytes(limits['memory'])}m"
    options = [
        "--user", str(pod["securityContext"]["runAsUser"]),
        "--memory", memory,
        "--memory-swap", memory,
        "--cpus", str(cpus(str(limits["cpu"]))),
    ]  # fmt: skip
    security = container["securityContext"]
    if security.get("readOnlyRootFilesystem"):
        options.append("--read-only")
    if "ALL" in security.get("capabilities", {}).get("drop", []):
        options += ["--cap-drop", "ALL"]
    if security.get("allowPrivilegeEscalation") is False:
        options += ["--security-opt", "no-new-privileges"]
    volumes = {v["name"]: v for v in pod.get("volumes", [])}
    for mount in container.get("volumeMounts", []):
        if "emptyDir" not in volumes[mount["name"]]:
            raise SystemExit(f"volume {mount['name']}: only emptyDir is reproduced here")
        options += ["--tmpfs", f"{mount['mountPath']}:rw,mode=1777"]
    return options


def main() -> int:
    service, image = sys.argv[1], sys.argv[2]
    pod, values = deployment(service)
    container = pod["containers"][0]
    port = container["ports"][0]["containerPort"]
    postgres_host = values["infra"]["postgresHost"]
    redis_host = values["infra"]["redisHost"]
    env = environment(container, redis_host)
    database = urlsplit(env.get("DATABASE_URL", "")).path.lstrip("/") or "wildframe"
    password = env.get("POSTGRES_PASSWORD", secrets.token_hex(32))

    name = f"boot-{service}-{os.getpid()}"
    network, postgres, redis = f"{name}-net", f"{name}-pg", f"{name}-redis"
    docker("network", "create", "--internal", network)
    try:
        docker(
            "run", "-d", "--name", postgres, "--network", network,
            "--network-alias", postgres_host,
            "-e", "POSTGRES_USER=wildframe", "-e", f"POSTGRES_PASSWORD={password}",
            "-e", f"POSTGRES_DB={database}", pull(POSTGRES),
        )  # fmt: skip
        docker(
            "run", "-d", "--name", redis, "--network", network,
            "--network-alias", redis_host, pull(REDIS),
        )  # fmt: skip
        ready = ("exec", postgres, "pg_isready", "-h", "127.0.0.1", "-U", "wildframe")
        for _ in range(60):
            if docker(*ready, check=False).returncode == 0:
                break
            time.sleep(1)
        else:
            raise SystemExit("PostgreSQL did not start")

        passed = [arg for key, value in env.items() for arg in ("-e", f"{key}={value}")]
        docker("run", "-d", "--name", name, "--network", network,
               *run_options(pod), *passed, image)  # fmt: skip
        # Asked at the pod's own address, as the kubelet's probe is, and then
        # under the service name, as the other services ask.
        probe = (
            "import socket, urllib.request as u;"
            "ip = socket.gethostbyname(socket.gethostname());"
            f"url = f'http://{{ip}}:{port}/health';"
            "u.urlopen(url, timeout=3);"
            f"u.urlopen(u.Request(url, headers={{'Host': '{service}:{port}'}}), timeout=3)"
        )
        started = time.monotonic()
        while time.monotonic() - started < TIMEOUT_SECONDS:
            state = docker("inspect", "-f", "{{.State.Running}} {{.State.OOMKilled}}", name).stdout
            running, killed = state.split()
            if running != "true" or killed == "true":
                break
            if docker("exec", name, "python", "-c", probe, check=False).returncode == 0:
                print(f"{service}: /health answered after {time.monotonic() - started:.0f} s")
                return 0
            time.sleep(2)
        logs = docker("logs", "--tail", "80", name, check=False)
        print(logs.stdout + logs.stderr)
        state = docker("inspect", "-f", "{{.State.Status}} oom={{.State.OOMKilled}}", name).stdout
        print(f"{service}: no answer from /health ({state.strip()})")
        return 1
    finally:
        docker("rm", "-f", "-v", name, postgres, redis, check=False)
        docker("network", "rm", network, check=False)


if __name__ == "__main__":
    sys.exit(main())

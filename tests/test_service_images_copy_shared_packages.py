"""Every service image must contain the shared SDK packages its code imports.

Dev compose mounts packages/sdk, so a missing COPY in a Dockerfile only shows up
when the production image starts: ``ModuleNotFoundError: No module named
'wildframe_auth'`` at import time. This test compares, per service and per image
stage, the ``wildframe_*`` packages the service imports with what the Dockerfile
copies into /app, and checks the copy uses the importable directory (the inner
``wildframe_auth/wildframe_auth``, not the project directory holding pyproject.toml).
"""

import ast
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SDK = REPO / "packages" / "sdk"
SERVICES = sorted(p.parent.name for p in (REPO / "services").glob("*/Dockerfile"))
SHARED = sorted(p.name for p in SDK.glob("wildframe_*") if p.is_dir())


def importable_dir(pkg: str) -> str:
    """Path under packages/sdk that must be copied so `import pkg` works from /app."""
    inner = SDK / pkg / pkg / "__init__.py"
    return f"packages/sdk/{pkg}/{pkg}" if inner.exists() else f"packages/sdk/{pkg}"


def imported_shared_packages(service: str) -> set[str]:
    found: set[str] = set()
    for path in (REPO / "services" / service).rglob("*.py"):
        rel = path.relative_to(REPO / "services" / service)
        if "tests" in rel.parts or rel.name.startswith("test_") or "alembic" in rel.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            found.update(n.split(".")[0] for n in names if n.split(".")[0] in SHARED)
    return found


def stages_with_app(service: str) -> dict[str, list[tuple[str, str]]]:
    """Stage name -> [(copy source, copy destination)] for stages that ship the service code."""
    text = (REPO / "services" / service / "Dockerfile").read_text(encoding="utf-8")
    text = re.sub(r"\\\n", " ", text)
    stages: dict[str, list[tuple[str, str]]] = {}
    current = None
    for line in text.splitlines():
        line = line.strip()
        m = re.match(r"FROM\s+\S+(?:\s+AS\s+(\S+))?", line, re.I)
        if m:
            current = m.group(1) or f"stage{len(stages)}"
            stages[current] = []
        elif current and re.match(r"COPY\s", line, re.I) and "--from=" not in line:
            parts = line.split()[1:]
            parts = [p for p in parts if not p.startswith("--")]
            if len(parts) >= 2:
                stages[current].append((parts[0].rstrip("/"), parts[-1].rstrip("/")))
    return {
        name: copies
        for name, copies in stages.items()
        if any(dst == "/app" and src == f"services/{service}" for src, dst in copies)
    }


def test_every_service_has_runtime_stages():
    assert SERVICES and SHARED
    for service in SERVICES:
        assert len(stages_with_app(service)) >= 2, f"{service}: no stage copies the app code"


@pytest.mark.parametrize("service", SERVICES)
def test_dockerfile_copies_imported_shared_packages(service):
    needed = imported_shared_packages(service)
    problems = []
    for stage, copies in stages_with_app(service).items():
        for pkg in sorted(needed):
            if (importable_dir(pkg), f"/app/{pkg}") not in copies:
                problems.append(f"stage '{stage}' lacks: COPY {importable_dir(pkg)} /app/{pkg}")
    assert not problems, f"{service} imports {sorted(needed)} but " + "; ".join(problems)


@pytest.mark.parametrize("service", SERVICES)
def test_requirements_install_what_observability_imports(service):
    """wildframe_observability imports opentelemetry at module level; images only get
    what requirements.txt installs, not the SDK's own pyproject dependencies."""
    if "wildframe_observability" not in imported_shared_packages(service):
        pytest.skip("service does not import wildframe_observability")
    text = (REPO / "services" / service / "requirements.txt").read_text(encoding="utf-8")
    assert re.search(r"^opentelemetry-api[=<>~]", text, re.M), f"{service}: add opentelemetry-api"

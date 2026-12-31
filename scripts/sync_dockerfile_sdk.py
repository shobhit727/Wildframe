#!/usr/bin/env python3
"""Make every service Dockerfile COPY the SDK packages its app code imports.

Generator, not hand edits: run after adding an SDK import. Idempotent. Nested
packages (``packages/sdk/<p>/<p>``) are copied from the inner directory so that
``import <p>`` resolves under /app; flat packages are copied whole.
"""
import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / "packages/sdk"
PACKAGES = sorted(p.name for p in SDK.iterdir() if p.name.startswith("wildframe_") and p.is_dir())


def src_for(pkg: str) -> str:
    nested = (SDK / pkg / pkg / "__init__.py").exists()
    return f"packages/sdk/{pkg}/{pkg}" if nested else f"packages/sdk/{pkg}"


def imported_sdk_packages(service: Path) -> set[str]:
    found: set[str] = set()
    for path in (service / "app").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            found.update(n.split(".")[0] for n in names if n.split(".")[0] in PACKAGES)
    return found


def stages(text: str) -> list[list[str]]:
    out: list[list[str]] = []
    for line in text.splitlines():
        if line.startswith("FROM "):
            out.append([])
        if out:
            out[-1].append(line)
    return out


def copied_in(stage: list[str]) -> dict[str, str]:
    """pkg -> source path for every SDK COPY in the stage."""
    result = {}
    for line in stage:
        m = re.match(r"COPY (packages/sdk/(wildframe_\w+)(?:/\w+)?) /app/(\w+)\s*$", line)
        if m:
            result[m.group(3)] = m.group(1)
    return result


def main() -> int:
    for service in sorted((ROOT / "services").iterdir()):
        dockerfile = service / "Dockerfile"
        if not dockerfile.exists():
            continue
        needed = imported_sdk_packages(service)
        lines = dockerfile.read_text(encoding="utf-8").splitlines()
        result: list[str] = []
        current: list[str] = []

        def flush() -> None:
            if not current:
                return
            if any(l == f"COPY services/{service.name} /app" for l in current):
                have = copied_in(current)
                fixed = []
                for l in current:
                    m = re.match(r"COPY packages/sdk/(wildframe_\w+)(?:/\w+)? /app/(\w+)\s*$", l)
                    if m and m.group(2) in PACKAGES:
                        l = f"COPY {src_for(m.group(2))} /app/{m.group(2)}"
                        have[m.group(2)] = src_for(m.group(2))
                    fixed.append(l)
                missing = [p for p in sorted(needed) if p not in have]
                if missing:
                    idx = max(
                        (k for k, l in enumerate(fixed) if l.startswith("COPY packages/sdk/")),
                        default=next(k for k, l in enumerate(fixed) if l.startswith(f"COPY services/{service.name} /app")),
                    )
                    for p in reversed(missing):
                        fixed.insert(idx + 1, f"COPY {src_for(p)} /app/{p}")
                result.extend(fixed)
            else:
                result.extend(current)

        for line in lines:
            if line.startswith("FROM "):
                flush()
                current = []
            current.append(line)
        flush()
        if not any(l.startswith("FROM ") for l in lines):
            continue
        new = "\n".join(result) + "\n"
        if new != dockerfile.read_text(encoding="utf-8"):
            dockerfile.write_text(new, encoding="utf-8")
            print("updated", dockerfile.relative_to(ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Shipped image stages upgrade their OS packages (the pinned base lags Debian/Alpine)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SERVICES = sorted(REPO.glob("services/*/Dockerfile"))


def _stage(path: Path, name: str) -> str:
    text = path.read_text(encoding="utf-8")
    stages = re.split(r"(?m)^(?=FROM )", text)
    found = [s for s in stages if s.splitlines() and s.splitlines()[0].endswith(f" AS {name}")]
    assert len(found) == 1, f"{path}: no single {name} stage"
    return found[0]


def test_every_service_is_covered() -> None:
    assert len(SERVICES) == 15


@pytest.mark.parametrize("dockerfile", SERVICES, ids=lambda p: p.parent.name)
def test_service_production_stage_upgrades_debian_packages(dockerfile: Path) -> None:
    assert "apt-get upgrade -y" in _stage(dockerfile, "production")


def test_web_runner_upgrades_alpine_packages_and_drops_npm() -> None:
    runner = _stage(REPO / "apps" / "web" / "Dockerfile", "runner")
    assert "apk upgrade --no-cache" in runner
    assert "/usr/local/lib/node_modules/npm" in runner

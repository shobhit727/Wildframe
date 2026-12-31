"""Every SDK package a service imports must be COPY'd into each of its image stages.

Production images only contain what the Dockerfile copies; dev compose bind-mounts
packages/sdk, which hides a missing COPY until the image is run. ``docker build``
is not available in every environment, so this check is static. Fix drift with
``python scripts/sync_dockerfile_sdk.py``.
"""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("sync_sdk", ROOT / "scripts/sync_dockerfile_sdk.py")
sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync)

SERVICES = sorted(p.name for p in (ROOT / "services").iterdir() if (p / "Dockerfile").exists())


def _app_stages(service: str) -> list[list[str]]:
    text = (ROOT / "services" / service / "Dockerfile").read_text(encoding="utf-8")
    return [
        st for st in sync.stages(text) if f"COPY services/{service} /app" in st
    ]


def test_all_fifteen_services_are_checked():
    assert len(SERVICES) == 15


@pytest.mark.parametrize("service", SERVICES)
def test_service_images_copy_every_imported_sdk_package(service):
    needed = sync.imported_sdk_packages(ROOT / "services" / service)
    stages = _app_stages(service)
    assert stages, "no image stage copies the service code"
    for stage in stages:
        have = sync.copied_in(stage)
        missing = sorted(needed - set(have))
        assert not missing, f"{service}: image stage does not COPY {missing}"
        for pkg in needed:
            # nested packages must be copied from the inner directory, else
            # `import <pkg>` resolves to an empty namespace package
            assert have[pkg] == sync.src_for(pkg), (service, pkg, have[pkg])


def test_the_scan_sees_real_imports():
    # Guards the scan itself against silently finding nothing.
    assert "wildframe_observability" in sync.imported_sdk_packages(ROOT / "services/content-service")

"""Dependabot must watch every manifest directory (issue #1306).

The config used to list only the repo root, so the 15 service lockfiles, the SDK
packages and every digest-pinned base image were never proposed for update. Adding
a service or SDK package without adding it to ``.github/dependabot.yml`` now fails
here instead of silently going unwatched.
"""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CONFIG = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text(encoding="utf-8"))


def _watched(ecosystem: str) -> set[str]:
    watched: set[str] = set()
    for update in CONFIG["updates"]:
        if update["package-ecosystem"] != ecosystem:
            continue
        for directory in update.get("directories") or [update["directory"]]:
            if "*" in directory:
                watched.update(
                    "/" + str(p.relative_to(ROOT)) for p in ROOT.glob(directory.lstrip("/"))
                )
            else:
                watched.add(directory)
    return watched


def _dirs_with(*names: str, under: tuple[str, ...]) -> set[str]:
    found: set[str] = set()
    for base in under:
        for child in sorted((ROOT / base).iterdir()):
            if child.is_dir() and any((child / n).exists() for n in names):
                found.add("/" + str(child.relative_to(ROOT)))
    return found


def test_there_are_fifteen_services_and_four_sdk_packages():
    # Guards the expectations below against a moved or renamed layout.
    assert len(_dirs_with("pyproject.toml", under=("services",))) == 15
    assert len(_dirs_with("pyproject.toml", under=("packages/sdk",))) == 4


def test_every_service_and_sdk_package_is_watched_for_pip():
    expected = _dirs_with("pyproject.toml", "requirements.txt", under=("services", "packages/sdk"))
    missing = expected - _watched("pip")
    assert not missing, f"not covered by a pip entry in .github/dependabot.yml: {sorted(missing)}"


def test_every_dockerfile_directory_is_watched_for_docker():
    expected = _dirs_with("Dockerfile", under=("services", "apps"))
    missing = expected - _watched("docker")
    assert (
        not missing
    ), f"not covered by a docker entry in .github/dependabot.yml: {sorted(missing)}"


def test_web_app_and_workflows_are_watched():
    assert "/apps/web" in _watched("npm")
    assert "/" in _watched("npm")
    assert "/" in _watched("github-actions")


def test_every_entry_has_a_schedule_and_the_grouped_ones_group_something():
    for update in CONFIG["updates"]:
        assert update["schedule"]["interval"] == "weekly"
    for ecosystem in ("pip", "docker"):
        multi = [
            u
            for u in CONFIG["updates"]
            if u["package-ecosystem"] == ecosystem and "directories" in u
        ]
        assert multi and all(u.get("groups") for u in multi)


def test_opentelemetry_packages_are_grouped_so_they_move_together():
    # AGENTS.md section 20: the OpenTelemetry family pins itself exactly.
    entry = next(
        u for u in CONFIG["updates"] if u["package-ecosystem"] == "pip" and "directories" in u
    )
    assert entry["groups"]["opentelemetry"]["patterns"] == ["opentelemetry-*"]


def test_web_base_images_are_digest_pinned():
    for name in ("Dockerfile", "Dockerfile.simple"):
        froms = [
            line
            for line in (ROOT / "apps/web" / name).read_text(encoding="utf-8").splitlines()
            if line.startswith("FROM ")
        ]
        assert froms and all("@sha256:" in line for line in froms), (name, froms)

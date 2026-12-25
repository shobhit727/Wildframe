"""0003 turns existing creator accounts into studios, up, down and up again."""

import asyncio
import importlib.util
import os
import sys
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

SERVICE_DIR = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "migration_checks", SERVICE_DIR.parents[1] / "scripts" / "migration_checks.py"
)
mc = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = mc
_spec.loader.exec_module(mc)

#: n -> (invitation status, contract reference, account is_active or None for no account)
CASES = {
    1: ("ACTIVE", "C-1", True),
    2: ("SUSPENDED", "C-2", False),
    3: ("ENDED", "C-3", True),
    4: (None, None, True),  # never invited
    5: (None, None, False),
    6: ("ACTIVE", "C-6", None),  # invited, not onboarded
    7: ("ACTIVE", "C-7", False),
    8: ("SUSPENDED", "", None),  # a suspended stranger: no studio
    9: ("SUSPENDED", "", True),
}
EXPECTED = {
    1: "ACTIVE",
    2: "SUSPENDED",
    3: "ENDED",
    4: "PENDING",
    5: "SUSPENDED",
    6: "ACTIVE",
    7: "SUSPENDED",
    9: "SUSPENDED",
}

SEED = []
for n, (status, reference, active) in CASES.items():
    user = UUID(int=n)
    if status:
        SEED.append(
            "INSERT INTO creator_invitations VALUES "
            f"('{user}', '{reference}', '{status}', now(), now())"
        )
    if active is not None:
        SEED.append(
            "INSERT INTO creator_accounts (id, user_id, display_name, bio, region_code, currency,"
            " kyc_status, is_active, created_at, updated_at) VALUES "
            f"('{UUID(int=1000 + n)}', '{user}', 'name {n}', '', 'IN', 'INR', 'PENDING',"
            f" {active}, now(), now())"
        )


def _run(url, statements, fetch=None):
    async def go():
        engine = create_async_engine(url)
        async with engine.begin() as conn:
            for statement in statements:
                await conn.execute(text(statement))
            rows = (await conn.execute(text(fetch))).all() if fetch else None
        await engine.dispose()
        return rows

    return asyncio.run(go())


def _alembic(url, *args):
    proc = mc.alembic(SERVICE_DIR, url, *args)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_accounts_become_studios_with_one_owner():
    admin = os.environ.get("TEST_DATABASE_URL")
    container = None
    if not admin:
        from testcontainers.postgres import PostgresContainer

        container = PostgresContainer("postgres:15")
        container.start()
        admin = container.get_connection_url()
    try:
        with mc.scratch_database(admin) as url:
            _alembic(url, "upgrade", "0002")
            _run(url, SEED)
            before = _run(url, [], "SELECT * FROM creator_accounts ORDER BY id")
            for step in (("upgrade", "0003"), ("downgrade", "0002"), ("upgrade", "0003")):
                _alembic(url, *step)
                assert _run(url, [], "SELECT * FROM creator_accounts ORDER BY id") == before
                if step[0] == "downgrade":
                    continue
                studios = _run(url, [], "SELECT id, status::text, name FROM studios")
                assert {row[0].int: row[1] for row in studios} == EXPECTED
                assert {row[0].int: row[2] for row in studios}[1] == "name 1"
                members = _run(
                    url,
                    [],
                    "SELECT studio_id, user_id, role::text, all_titles, status::text"
                    " FROM studio_members",
                )
                assert sorted(members) == sorted(
                    (UUID(int=n), UUID(int=n), "OWNER", True, "ACTIVE") for n in EXPECTED
                )
    finally:
        if container:
            container.stop()

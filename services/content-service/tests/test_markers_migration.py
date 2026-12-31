"""0004 goes down and up again on a real PostgreSQL.

``test_migrations.py`` (identical in every service) already compares upgrade
with the models.
"""

from tests.test_migrations import _ok, admin_url, mc, SERVICE_DIR  # noqa: F401


def test_title_markers_down_and_up(admin_url):  # noqa: F811
    with mc.scratch_database(admin_url) as url:
        _ok(mc.alembic(SERVICE_DIR, url, "upgrade", "head"), "upgrade")
        _ok(mc.alembic(SERVICE_DIR, url, "downgrade", "0003"), "downgrade to 0003")
        assert "title_markers" not in str(mc.reflect(url))
        _ok(mc.alembic(SERVICE_DIR, url, "upgrade", "head"), "upgrade again")
        _ok(mc.alembic(SERVICE_DIR, url, "check"), "check")
        assert "title_markers" in str(mc.reflect(url))

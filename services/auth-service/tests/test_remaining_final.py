"""A small check that the database module file is still in place."""


def test_auth_final_remaining():
    import pathlib

    assert pathlib.Path("app/core/database.py").exists()

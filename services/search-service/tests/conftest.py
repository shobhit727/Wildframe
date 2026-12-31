"""Test setup: points DATABASE_URL at a throwaway in-memory database before the app is imported."""

import os

os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")

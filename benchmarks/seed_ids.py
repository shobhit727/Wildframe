"""Ids of the seeded rows, so seed.py and the load generators agree. Standard library only."""

import uuid

PASSWORD = "Bench-Passw0rd!2026"  # synthetic users in a throwaway database
LOAD_USERS = 200


def uid(kind, n):
    return str(uuid.uuid5(uuid.NAMESPACE_OID, f"{kind}-{n}"))


def email(n):
    return f"bench{n}@example.com"

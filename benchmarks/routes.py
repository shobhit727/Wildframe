"""The measured requests: (name, method, path, needs a token, body).

{uid} {title} {session} are filled per user. Shared by measure.py and locustfile.py,
so it must import nothing outside the standard library.
"""

import uuid

import seed_ids

C, S, B = "/content/api/v1", "/search/api/v1/search", "/billing/api/v1/billing"
P = "/streaming/api/v1/playback-sessions"
CREATOR = "/creators/api/v1/creators"
REC = "/recommendations/api/v1/recommendations"

ROUTES = [
    ("browse", "GET", C + "/content?page=2&page_size=20", True, None),
    ("genres", "GET", C + "/genres", True, None),
    ("title", "GET", C + "/content/{title}", True, None),
    ("trending", "GET", C + "/content/trending", True, None),
    ("search", "GET", S + "/query?q=dragon", True, None),
    ("search_trending", "GET", S + "/trending", True, None),
    ("sign_in", "POST", "/auth/api/v1/auth/login", False, "login"),
    ("refresh", "POST", "/auth/api/v1/auth/refresh", False, "refresh"),
    ("me", "GET", "/auth/api/v1/auth/me", True, None),
    ("profile", "GET", "/users/api/v1/profiles/{uid}", True, None),
    ("playback_start", "POST", P, True, "start"),
    ("playback_update", "PATCH", P + "/{session}", True, "update"),
    ("billing", "GET", B + "/subscription/{uid}", True, None),
    ("recommendations", "GET", REC + "/for-user/{uid}", True, None),
    ("studio_account", "GET", CREATOR + "/me", True, None),
    ("studio_balance", "GET", CREATOR + "/me/balance", True, None),
    ("studio_ledger", "GET", CREATOR + "/me/ledger", True, None),
    ("studio_floor", "GET", CREATOR + "/me/floor", True, None),
]
EXPECT = {"playback_start": 201}


def body(kind, user):
    if kind == "login":
        return {"email": user["email"], "password": seed_ids.PASSWORD}
    if kind == "refresh":
        return {"refresh_token": user["refresh"]}
    if kind == "start":
        return {
            "user_id": user["uid"],
            "content_id": user["title"],
            "device_id": "bench-" + str(uuid.uuid4())[:8],
            "protocol": "hls",
            "resolution": "1080p",
            "bitrate_kbps": 5000,
            "total_duration_seconds": 1440,
        }
    if kind == "update":
        return {"current_position_seconds": 30}
    return None

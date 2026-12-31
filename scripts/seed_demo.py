"""Seed the Wildframe local stack with demo data so the UI has real content.

Hits each service through the gateway (TLS via Caddy):

  auth-service      8000  -> /api/v1/auth/...
  content-service   8000  -> /api/v1/...

Creates: genres, a demo user, ~10 movies, 3 shows with seasons+episodes.
Posters/backdrops use picsum.photos placeholder images so the UI renders.

Demo credentials are environment-driven. Set WILDFRAME_DEMO_EMAIL /
WILDFRAME_DEMO_PASSWORD (or DEMO_EMAIL / DEMO_PASSWORD / DEMO_PASS) before
running. If no password is provided a random one is generated and printed
once.

Production guard: refuses to run when ENVIRONMENT=production or when
DATABASE_URL points to a non-disposable host unless DEV_SEED_ALLOWED=true.
"""

import os
import secrets
import sys
import uuid
from urllib.parse import urlparse

import httpx

GATEWAY = os.getenv("WF_API_URL") or os.getenv("WILDFRAME_GATEWAY") or "https://localhost:8000"
DEMO_USER_ID = "e4019888-fc5b-4264-9952-39c44f869686"
AUTH = f"{GATEWAY}/auth"
CONTENT = f"{GATEWAY}/content"
# content-service itself: publishing needs playable media, and demo titles have
# none, so the seed records it through an internal route the gateway hides.
CONTENT_DIRECT = os.getenv("WF_CONTENT_URL", "http://localhost:8003")
CONTENT_INTERNAL_TOKEN = os.getenv("CONTENT_INTERNAL_TOKEN", "wildframe-content-internal-dev")
DEMO_CREATOR_ID = "00000000-0000-4000-8000-000000000001"

BOLD, RED, GREEN, YELLOW, END = "\033[1m", "\033[31m", "\033[32m", "\033[33m", "\033[0m"


def get_demo_email() -> str:
    return os.getenv("WILDFRAME_DEMO_EMAIL") or os.getenv("DEMO_EMAIL") or "demo@wildframe.com"


def get_demo_password() -> str:
    """Returns the demo password from the environment, or makes a random one and prints it."""
    pwd = (
        os.getenv("WILDFRAME_DEMO_PASSWORD") or os.getenv("DEMO_PASSWORD") or os.getenv("DEMO_PASS")
    )
    if pwd:
        return pwd
    generated = secrets.token_urlsafe(16)
    print(
        f"  {YELLOW}generated demo password: {generated} (set WILDFRAME_DEMO_PASSWORD to reuse){END}"
    )
    return generated


def _is_disposable_db_url(url: str | None) -> bool:
    """Says whether a database URL points at a local or throwaway host (True) or not (False)."""
    if not url:
        return True
    low = url.lower()
    if "localhost" in low or "127.0.0.1" in low or "::1" in low:
        return True
    cleaned = url.replace("postgresql+asyncpg://", "postgresql://").replace(
        "postgresql+psycopg2://", "postgresql://"
    )
    try:
        parsed = urlparse(cleaned)
        host = (parsed.hostname or "").lower()
        if host in ("localhost", "127.0.0.1", "::1", "postgres"):
            return True
        if any(x in host for x in ("prod", "rds", "amazonaws", "aurora")):
            return False
        if host and host not in ("postgres",):
            return False
        return True
    except Exception:
        return False


def assert_seed_allowed() -> None:
    """Exits the script with code 1 when it would seed production or a non-disposable database.

    DEV_SEED_ALLOWED=true overrides both checks.
    """
    env = (os.getenv("ENVIRONMENT") or os.getenv("ENV") or "").strip().lower()
    override = os.getenv("DEV_SEED_ALLOWED", "").strip().lower() in ("1", "true", "yes")
    if env == "production" and not override:
        print(
            "refusing to seed: ENVIRONMENT=production (set DEV_SEED_ALLOWED=true to override explicitly)",
            file=sys.stderr,
        )
        sys.exit(1)
    db_url = os.getenv("DATABASE_URL")
    if db_url and not _is_disposable_db_url(db_url) and not override:
        print(
            "refusing to seed: DATABASE_URL looks non-disposable; set DEV_SEED_ALLOWED=true to override",
            file=sys.stderr,
        )
        sys.exit(1)


def ok(msg: str) -> None:
    print(f"  {GREEN}✔{END} {msg}")


def warn(msg: str) -> None:
    print(f"  {RED}!{END} {msg}")


DOCTYPES = [
    "Action",
    "Comedy",
    "Drama",
    "Sci-Fi",
    "Thriller",
    "Animation",
    "Documentary",
    "Fantasy",
]

MOVIES = [
    (
        "The Last Signal",
        "action",
        "A deep-space relay officer intercepts a message that should not exist.",
        129,
    ),
    (
        "Midnight Heist",
        "thriller",
        "A crew of thieves plans the perfect score on a train crossing the Alps.",
        111,
    ),
    (
        "Laugh Track",
        "comedy",
        "A washed-up sitcom star bets everything on a living-room stand-up tour.",
        104,
    ),
    (
        "Prism",
        "sci-fi",
        "A physicist discovers light can carry memories — and someone is listening.",
        138,
    ),
    (
        "The Long Winter",
        "drama",
        "Two sisters keep a mountain lodge alive through the hardest winter on record.",
        121,
    ),
    (
        "Dust & Roses",
        "drama",
        "A florist in a post-industrial port town rebuilds her family's shop.",
        97,
    ),
    (
        "Feral",
        "thriller",
        "A wildlife photographer records a pack of wolves — and they start recording back.",
        106,
    ),
    (
        "Solar Winds",
        "documentary",
        "Riding the storms of our sun with the engineers of the Parker probes.",
        89,
    ),
    (
        "The Cartographer",
        "fantasy",
        "A mapmaker discovers the world she draws changes the one she lives in.",
        133,
    ),
    (
        "Paper Planes",
        "animation",
        "A paper airplane takes a child on a journey across a giant's desk.",
        92,
    ),
]

SHOWS = [
    {
        "title": "Arc House",
        "slug": "arc-house",
        "desc": "Seven strangers share a haunted high-rise, and the house listens.",
        "genres": ["sci-fi", "thriller"],
        "seasons": [6, 5, 4],
    },
    {
        "title": "Blue Collar Kings",
        "slug": "blue-collar-kings",
        "desc": "A family builds a demolition empire one job at a time.",
        "genres": ["drama"],
        "seasons": [5, 5],
    },
    {
        "title": "Toast & Tonic",
        "slug": "toast-and-tonic",
        "desc": "Slice-of-life comedy following a late-night diner crew.",
        "genres": ["comedy"],
        "seasons": [4, 4, 4],
    },
]


def seed_subscription_and_moderation(user_id: str, token: str, password: str) -> None:
    """Gives the demo user a subscription and marks the account active, through the gateway.

    Each step is optional: a failure is printed and the seeding goes on.
    """
    import httpx as _hx

    gw = GATEWAY
    headers = {"Authorization": f"Bearer {token}"}
    try:
        r = _hx.post(
            f"{gw}/billing/api/v1/billing/subscribe/{user_id}",
            json={"tier": "svod"},
            headers=headers,
            verify=False,
            timeout=15,
        )
        print("subscribe:", r.status_code)
    except Exception as exc:  # noqa: BLE001
        print("subscribe skipped:", exc)
    try:
        r = _hx.post(
            f"{gw}/auth/api/v1/auth/step-up",
            json={"password": password},
            headers=headers,
            verify=False,
            timeout=15,
        )
        if r.status_code != 200:
            print(f"moderate skipped: step-up failed ({r.status_code})")
            return
        reauth_token = r.json()["step_up_token"]
    except Exception as exc:  # noqa: BLE001
        print("moderate skipped: step-up failed:", exc)
        return
    try:
        r = _hx.post(
            f"{gw}/admin/api/v1/admin/users/moderate",
            json={"user_id": user_id, "status": "active", "reason": "seed"},
            headers={**headers, "X-Admin-Reauth": reauth_token},
            verify=False,
            timeout=15,
        )
        print("moderate:", r.status_code)
    except Exception as exc:  # noqa: BLE001
        print("moderate skipped:", exc)


def main() -> None:
    """Seeds the demo data: the user, the genres, the movies, and the series with their episodes.

    Stops early when the demo user cannot log in.
    """
    assert_seed_allowed()
    demo_email = get_demo_email()
    demo_password = get_demo_password()
    is_generated = not (
        os.getenv("WILDFRAME_DEMO_PASSWORD") or os.getenv("DEMO_PASSWORD") or os.getenv("DEMO_PASS")
    )
    print(f"{BOLD}Seeding Wildframe demo data for {demo_email}{END}")
    if is_generated:
        print(
            f"  {YELLOW}using generated password (set WILDFRAME_DEMO_PASSWORD to make it stable){END}"
        )

    with httpx.Client(timeout=30, verify=False) as client:
        # Create the demo user if needed, then log in to get the access token.
        register_user(client, demo_email, demo_password)
        token = login(client, demo_email, demo_password)
        if not token:
            warn("login failed — seeding halted")
            return
        # Read the user id from the auth service; keep the fixed demo id if that fails.
        user_id = DEMO_USER_ID
        try:
            r = client.get(f"{AUTH}/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
            if r.status_code == 200:
                maybe = r.json().get("id")
                if maybe:
                    user_id = str(maybe)
        except Exception:
            pass
        client = auth_client(client, token)
        # Give the demo user a subscription and an active account.
        seed_subscription_and_moderation(user_id, token, demo_password)

        # Genres first, because the movies and series need them.
        genres = seed_genres(client)
        ok(f"{len(genres)} genres ready")

        g = {name.lower(): gd for name, gd in genres.items()}
        for title, slug, desc, dur in MOVIES:
            genre = [g[slug.lower()]]
            cid = create_content(client, title, slug, desc, "movie", genre, duration=dur)
            if cid:
                publish_demo(client, cid)
                ok(f"movie {title}")

        # Series: create each one, then its seasons and episodes, then publish the first episode.
        for show in SHOWS:
            show_genres = [genres[x] for x in show["genres"]]
            cid = create_content(
                client, show["title"], show["slug"], show["desc"], "series", show_genres
            )
            if not cid:
                warn(f"could not create series {show['title']}")
                continue
            ok(f"series {show['title']}")
            existing_seasons: dict[int, str] = {}
            try:
                r = client.get(f"{CONTENT}/api/v1/content/{cid}/seasons")
                if r.status_code == 200:
                    existing_seasons = {s["season_number"]: s["id"] for s in r.json()}
            except Exception:
                pass
            for s_no, ep_count in enumerate(show["seasons"], start=1):
                if s_no in existing_seasons:
                    sid = existing_seasons[s_no]
                else:
                    rs = client.post(
                        f"{CONTENT}/api/v1/content/{cid}/seasons",
                        json={"season_number": s_no, "title": f"Season {s_no}"},
                    )
                    if rs.status_code not in (200, 201):
                        warn(f"season create failed: {rs.status_code}")
                        continue
                    sid = rs.json()["id"]
                    existing_seasons[s_no] = sid
                for e in range(1, ep_count + 1):
                    client.post(
                        f"{CONTENT}/api/v1/content/{cid}/seasons/{sid}/episodes",
                        json={
                            "episode_number": e,
                            "title": f"Season {s_no} Episode {e}",
                            "duration_minutes": 42 + (e % 13),
                            "thumbnail_url": f"https://picsum.photos/seed/{show['slug']}-{s_no}-{e}/320/180",
                        },
                    )
                ok(f"  Season {s_no} ({ep_count} episodes)")
            first_season = existing_seasons.get(1)
            if first_season:
                r = client.get(f"{CONTENT}/api/v1/content/{cid}/seasons/{first_season}/episodes")
                if r.status_code == 200 and r.json():
                    publish_demo(client, cid, r.json()[0]["id"])

        if is_generated:
            print(
                f"\n{BOLD}Done.{END}  Log in at https://localhost:3000/login with {demo_email} "
                f"(password printed above; set WILDFRAME_DEMO_PASSWORD to make it stable)"
            )
        else:
            print(
                f"\n{BOLD}Done.{END}  Log in at https://localhost:3000/login with {demo_email} "
                f"(password from WILDFRAME_DEMO_PASSWORD / DEMO_PASSWORD)"
            )


def seed_genres(client: httpx.Client) -> dict[str, dict]:
    """Makes sure every DOCTYPES genre exists; returns them by slug, reusing existing ones."""

    def fetch() -> dict[str, dict]:
        """Returns the genres that already exist; a failed request counts as none."""
        out: dict[str, dict] = {}
        try:
            r = client.get(f"{CONTENT}/api/v1/genres")
            for gd in r.json():
                out[gd["slug"]] = gd
        except Exception:
            pass
        return out

    existing = fetch()
    for name in DOCTYPES:
        slug = name.lower().replace(" ", "-")
        if slug in existing:
            continue
        r = client.post(
            f"{CONTENT}/api/v1/genres",
            json={"name": name, "slug": slug, "description": f"{name} on Wildframe"},
        )
        if r.status_code in (200, 201):
            existing[slug] = r.json()
    return existing


def login(client: httpx.Client, email: str, password: str) -> str | None:
    """Logs the user in and returns the access token, or None (with a warning) when it fails."""
    r = client.post(
        f"{AUTH}/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    if r.status_code == 200:
        return r.json().get("access_token")
    warn(f"login failed: {r.status_code} {r.text[:120]}")
    return None


def auth_client(client: httpx.Client, token: str | None) -> httpx.Client:
    if token:
        client.headers["Authorization"] = f"Bearer {token}"
    return client


def register_user(client: httpx.Client, email: str, password: str) -> None:
    """Creates the demo user; an account that already exists is fine and only gets a note."""
    payload = {
        "email": email,
        "password": password,
        "first_name": "Demo",
        "last_name": "User",
    }
    r = client.post(f"{AUTH}/api/v1/auth/register", json=payload)
    if r.status_code in (200, 201):
        ok(f"created demo user {email}")
        return
    if r.status_code == 409 or (r.status_code == 400 and "exist" in r.text):
        ok("demo user already exists")
        return
    warn(f"could not create demo user: {r.status_code} {r.text[:160]}")


def create_content(
    client: httpx.Client,
    title: str,
    slug: str,
    desc: str,
    ctype: str,
    genres: list[dict],
    duration: int | None = None,
):
    """Creates one movie or series in content-service and returns its id.

    If creation fails, it reuses a title with the same slug when one exists; otherwise None.
    """
    payload = {
        "title": title,
        "slug": slug,
        "description": desc,
        "content_type": ctype,
        "original_language": "en",
        "poster_url": f"https://picsum.photos/seed/{slug}/300/450",
        "backdrop_url": f"https://picsum.photos/seed/{slug}/1280/720",
        "genre_ids": [g["id"] for g in genres],
        "creator_id": DEMO_CREATOR_ID,
    }
    if duration:
        payload["duration_minutes"] = duration
    r = client.post(f"{CONTENT}/api/v1/content", json=payload)
    if r.status_code in (200, 201):
        return r.json()["id"]
    existing = find_by_slug(client, slug)
    if existing:
        return existing["id"]
    warn(f"content create failed {r.status_code} {r.text[:140]}")
    return None


def publish_demo(client: httpx.Client, cid: str, episode_id: str | None = None) -> None:
    """Attach placeholder media (development only), approve it and publish the title."""
    upload_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"demo-upload/{cid}/{episode_id}"))
    try:
        marked = httpx.put(
            f"{CONTENT_DIRECT}/api/v1/internal/titles/{cid}/media",
            headers={"X-Internal-Token": CONTENT_INTERNAL_TOKEN},
            json={
                "creator_id": DEMO_CREATOR_ID,
                "episode_id": episode_id,
                "upload_id": upload_id,
                "job_id": DEMO_CREATOR_ID,
                "sha256": "0" * 64,
                "uploaded_at": "2000-01-01T00:00:00+00:00",
            },
            timeout=10,
        )
    except httpx.HTTPError as exc:
        warn(f"could not reach content-service at {CONTENT_DIRECT}: {type(exc).__name__}")
        return
    if marked.status_code >= 300:
        warn(f"could not attach demo media: {marked.status_code}")
        return
    approved = client.post(f"{CONTENT}/api/v1/title-versions/{upload_id}/approve")
    if approved.status_code != 200:
        warn(f"could not approve demo media: {approved.status_code}")
        return
    pr = client.post(f"{CONTENT}/api/v1/content/{cid}/publish", json={"status": "published"})
    if pr.status_code not in (200, 201):
        warn(f"publish failed {pr.status_code}")


def find_by_slug(client: httpx.Client, slug: str) -> dict | None:
    """Looks for a content item with this slug among the first 100; None when not found."""
    try:
        r = client.get(f"{CONTENT}/api/v1/content", params={"page": 1, "page_size": 100})
        for item in r.json():
            if item.get("slug") == slug:
                return item
    except Exception:
        pass
    return None


if __name__ == "__main__":
    main()

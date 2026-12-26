"""Fill the benchmark databases with a fixed, repeatable data set (random seed 7).

    python benchmarks/seed.py        # after `stack.py infra` and `stack.py schemas`
    python benchmarks/seed.py index  # after `stack.py up`: fill Elasticsearch

5,500 titles (1,100 of them series with episodes), 20,000 users with profile and
paid plan, 200,000 playback sessions, 100,000 recommendations, 200 creators.
The first 200 users are the load users (bench0..bench199@example.com).
"""

import random
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta

import stack

USERS, TITLES, SESSIONS, CREATORS, LOAD_USERS = 20_000, 5_500, 200_000, 200, 200
DATABASES = "auth users content streaming billing recommendation creators".split()
PASSWORD = "Bench-Passw0rd!2026"  # synthetic users in a throwaway database
NOW = datetime(2026, 12, 1, tzinfo=UTC)
RNG = random.Random(7)
WORDS = (
    "action drama comedy space love king night city river shadow garden dragon robot "
    "island winter summer signal archive echo orbit harbor forest engine crown"
).split()


def uid(kind, n):
    return str(uuid.uuid5(uuid.NAMESPACE_OID, f"{kind}-{n}"))


def title_id(n):
    return uid("title", n)


def user_id(n):
    return uid("user", n)


def when(days=365):
    return (NOW - timedelta(seconds=RNG.randrange(days * 86400))).isoformat()


def naive(days=365):
    return when(days)[:19]


def copy(db, table, columns, rows):
    body = "".join(
        "\t".join(r"\N" if v is None else str(v) for v in row) + "\n" for row in rows
    )
    stack.psql(db, f"COPY {table} ({columns}) FROM STDIN;\n{body}\\.\n")
    print(f"{db}.{table}")


def password_hash():
    code = (
        "from app.security import PasswordManager;"
        f"print(PasswordManager().hash_password({PASSWORD!r}))"
    )
    return subprocess.run(
        [stack.python("auth-service"), "-c", code],
        cwd=stack.REPO / "services/auth-service",
        env=stack.process_env("auth-service"),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()[-1]


def seed_auth():
    hashed = password_hash()
    copy(
        "auth_db",
        "users",
        "id,email,password_hash,first_name,last_name,email_verified,login_attempts,"
        "auth_version,mfa_enabled,created_at,updated_at,is_active",
        (
            (user_id(n), f"bench{n}@example.com", hashed, "Bench", f"User{n}", "t", 0, 1,
             "f", naive(), naive(), "t")
            for n in range(USERS)
        ),
    )  # fmt: skip


def seed_users():
    copy(
        "users_db",
        "user_profiles",
        "id,user_id,bio,country,language,public_profile,newsletter_subscribed,"
        "marketing_emails,completed_onboarding,profile_completeness,is_active,created_at,updated_at",
        (
            (uid("profile", n), user_id(n), "Watches a lot of animation.", "US", "en", "f", "f",
             "f", "t", 80, "t", naive(), naive())
            for n in range(USERS)
        ),
    )  # fmt: skip


def seed_content():
    genres = [(uid("genre", i), w.title(), w) for i, w in enumerate(WORDS[:12])]
    copy("content_db", "genre", "id,name,slug,created_at",
         ((*g, naive()) for g in genres))  # fmt: skip
    titles, links, seasons, episodes = [], [], [], []
    for n in range(TITLES):
        series = n % 5 == 0
        name = " ".join(RNG.sample(WORDS, 3)).title() + f" {n}"
        text = " ".join(RNG.choices(WORDS, k=60))
        titles.append(
            (title_id(n), name, f"title-{n}", text, "SERIES" if series else "MOVIE",
             "PUBLISHED", RNG.choice(["G", "PG", "14+", "16+"]), "en", "US",
             f"https://img.example.com/{n}/poster.jpg", f"https://img.example.com/{n}/back.jpg",
             round(RNG.uniform(3, 9.8), 1), round(RNG.uniform(30, 99), 1), RNG.randrange(100000),
             "f", "t", "t", "t", naive(1000), naive(), naive(1000), naive(1000), 24)
        )  # fmt: skip
        links += [(title_id(n), g[0]) for g in RNG.sample(genres, 2)]
        if series:
            for s in range(1, 3):
                season = uid("season", f"{n}-{s}")
                seasons.append((season, title_id(n), s, f"Season {s}", 8, naive(), naive()))
                episodes += [
                    (uid("episode", f"{n}-{s}-{e}"), title_id(n), season, e, f"Episode {e}",
                     text[:200], 24, "t", naive(), naive())
                    for e in range(1, 9)
                ]  # fmt: skip
    copy(
        "content_db",
        "content",
        "id,title,slug,description,content_type,status,maturity_rating,original_language,country,"
        "poster_url,backdrop_url,imdb_rating,audience_score,total_votes,is_premium,can_download,"
        "can_stream,is_original,release_date,updated_at,created_at,published_at,duration_minutes",
        titles,
    )
    copy("content_db", "content_genre", "content_id,genre_id", links)
    copy("content_db", "season",
         "id,content_id,season_number,title,episode_count,created_at,updated_at", seasons)  # fmt: skip
    copy("content_db", "episode",
         "id,content_id,season_id,episode_number,title,description,duration_minutes,"
         "is_available,created_at,updated_at", episodes)  # fmt: skip


def seed_streaming():
    def rows():
        for n in range(SESSIONS):
            user = n % USERS
            # Each load user has a long history (about 60 rows) like a heavy viewer.
            if n % 17 == 0:
                user = n % LOAD_USERS
            start = naive()
            yield (
                uid("session", n), user_id(user), title_id(RNG.randrange(TITLES)), f"device-{user}",
                "COMPLETED", RNG.randrange(1400), 1440, "HLS", "1080p", 5000, 0.0, 0, 0,
                start, start, start, start,
            )  # fmt: skip

    copy(
        "streaming_db",
        "playback_session",
        "id,user_id,content_id,device_id,status,current_position_seconds,total_duration_seconds,"
        "protocol,resolution,bitrate_kbps,buffer_health_seconds,dropped_frames,stalls_count,"
        "started_at,last_activity_at,created_at,updated_at",
        rows(),
    )


def seed_billing():
    copy(
        "billing_db",
        "subscriptions",
        "id,user_id,tier,monthly_price,currency,status,started_at,renewal_date,is_active,"
        "created_at,updated_at,cancel_at_period_end,legacy_cancel_suspect",
        (
            (uid("sub", n), user_id(n), "SVOD", "9.99", "USD", "ACTIVE", naive(),
             "2027-01-01T00:00:00", "t", naive(), naive(), "f", "f")
            for n in range(USERS)
        ),
    )  # fmt: skip


def seed_recommendations():
    copy(
        "recommendation_db",
        "recommendations",
        "id,user_id,content_id,score,reason,algorithm,created_at",
        (
            (uid("rec", f"{u}-{i}"), user_id(u), title_id(RNG.randrange(TITLES)),
             round(RNG.random(), 3), "Because you watched", "seed", naive(30))
            for u in range(5000)
            for i in range(20)
        ),
    )  # fmt: skip


def seed_creators():
    copy("creators_db", "creator_accounts",
         "id,user_id,display_name,bio,region_code,currency,kyc_status,is_active,created_at,updated_at",
         ((uid("creator", n), user_id(n), f"Studio {n}", "An animation studio.", "US", "USD",
           "VERIFIED", "t", naive(), naive()) for n in range(CREATORS)))  # fmt: skip
    copy("creators_db", "creator_invitations",
         "user_id,contract_reference,status,created_at,updated_at",
         ((user_id(n), f"C-{n}", "ACTIVE", naive(), naive()) for n in range(CREATORS)))  # fmt: skip
    copy("creators_db", "payout_ledger",
         "id,creator_id,idempotency_key,period_start,period_end,view_minutes,floor_cents,"
         "pool_topup_cents,share_cents,stripe_fee_cents,net_cents,status,created_at",
         ((uid("ledger", f"{n}-{m}"), uid("creator", n), f"k-{n}-{m}", f"{2024 + m // 12}-{m % 12 + 1:02}-01", f"{2024 + m // 12}-{m % 12 + 1:02}-28",
           1000, 100, 0, 500, 10, 590, "TRANSFERRED", naive())
          for n in range(CREATORS) for m in range(24)))  # fmt: skip
    copy("creators_db", "effective_floors",
         "id,creator_id,per_minute_amount,currency,effective_from,created_at",
         ((uid("floor", n), uid("creator", n), "0.01", "USD", naive(), naive())
          for n in range(CREATORS)))  # fmt: skip
    copy("creators_db", "creator_pool_balances", "id,creator_id,accrued_cents,contributed_cents",
         ((uid("pool", n), uid("creator", n), 5000, 100) for n in range(CREATORS)))  # fmt: skip


def empty():
    for db in DATABASES:
        stack.psql(
            f"{db}_db",
            "DO $$ DECLARE t text; BEGIN FOR t IN SELECT tablename FROM pg_tables WHERE "
            "schemaname='public' AND tablename <> 'alembic_version' LOOP EXECUTE "
            "format('TRUNCATE %I CASCADE', t); END LOOP; END $$;",
        )


def main():
    empty()
    for step in (seed_auth, seed_users, seed_content, seed_streaming, seed_billing,
                 seed_recommendations, seed_creators):  # fmt: skip
        step()
    for db in DATABASES:
        stack.psql(f"{db}_db", "ANALYZE")


# Search is filled by search-service's own reindex, so the mapping is the real one.
# It reads the catalog from content-service, which must be up.
INDEX = """
import asyncio
from app.api.search_routes import es_client
from app.core.database import DatabaseManager
from app.repositories import SearchIndexRepository, SearchQueryRepository
from app.services import SearchService

async def main():
    await DatabaseManager.init()
    async with DatabaseManager.session_factory.begin() as db:
        service = SearchService(es_client(), SearchQueryRepository(db), SearchIndexRepository(db))
        print(await service.reindex_catalog())
    await es_client().close()

asyncio.run(main())
"""


def index():
    # A benchmark machine's disk is often above Elasticsearch's watermarks.
    stack.sh(
        "curl", "-sf", "-XPUT", f"http://127.0.0.1:{stack.ES_PORT}/_cluster/settings",
        "-H", "Content-Type: application/json", "-d",
        '{"persistent":{"cluster.routing.allocation.disk.threshold_enabled":false}}',
    )  # fmt: skip
    done = subprocess.run(
        [stack.python("search-service"), "-c", INDEX],
        cwd=stack.REPO / "services/search-service",
        env=stack.process_env("search-service"),
        capture_output=True,
        text=True,
    )
    if done.returncode:
        raise SystemExit(done.stderr[-1500:])
    print("search index", done.stdout.strip().splitlines()[-1][:200])


if __name__ == "__main__":
    if sys.argv[1:] != ["index"]:
        main()
    else:
        index()

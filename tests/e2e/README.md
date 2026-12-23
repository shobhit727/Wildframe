# Real-stack E2E tests

Black-box tests that drive the **running** Wildframe stack through the gateway
(`https://localhost:8000`) with `httpx`, and assert what actually happened: database rows,
Kafka-driven state, Elasticsearch documents, Mailpit messages. Nothing is mocked.

Why this exists: a green CI run is not evidence the application works (AGENTS.md section 1).
The unit suites mock the layer where the defects were, and `tests/integration/` **skips**
itself when the stack is down. This suite never skips: no stack, no green.

## Run it

```bash
# 1. a stack. Host mode needs no image build (details: scripts/README.md)
scripts/e2e-hoststack.sh up              # infra containers + 15 services; waits for health, exit 1 if not
# 2. the test dependencies
python -m pip install -r tests/e2e/requirements.txt
# 3. the tests
pytest tests/e2e -v                      # everything
pytest tests/e2e -m smoke -v             # the fast set
```

If the stack is not there, pytest ends immediately with exit code 2 and a message listing every
missing piece. **There is no skip.** Do not add one.

Against another stack (CI compose, a remote box), set what differs. Defaults target the host stack.

| Variable | Default | Meaning |
|---|---|---|
| `E2E_BASE_URL` | `https://localhost:8000` | the gateway |
| `E2E_DB_DSN_<SVC>` | `postgresql://wildframe:...@127.0.0.1:55432/<svc>_db` | per-service DSN, `<SVC>` is `AUTH`, `USER`, `CONTENT`, `STREAMING`, `SEARCH`, `RECOMMENDATION`, `BILLING`, `ANALYTICS`, `NOTIFICATION`, `MEDIA`, `ADMIN`, `CREATORS`, `MODERATION`, `UPLOADS` |
| `E2E_PG_HOST` / `E2E_PG_PORT` / `E2E_PG_USER` / `E2E_PG_PASSWORD` | `127.0.0.1` / `55432` / dev values | used for every DSN you did not set (compose publishes `5432`) |
| `E2E_ES_URL` | `http://127.0.0.1:9200` | Elasticsearch |
| `E2E_MAILPIT_URL` | `http://127.0.0.1:8025` | Mailpit REST; **empty** = this stack has no Mailpit |
| `E2E_KAFKA_BOOTSTRAP` | `localhost:9092` | for tests that need to read topics |
| `E2E_CA_BUNDLE` / `E2E_TLS_VERIFY` | dev cert in `apps/web/certificates` / `1` | TLS is verified against the repo dev cert. `E2E_TLS_VERIFY=0` is an explicit opt-out |
| `E2E_HOP_TIMEOUT` | `30` | default seconds for one async hop in `wait_until` |
| `E2E_LOG_DIR` | `.e2e-stack/logs` | host-stack service logs, appended to `wait_until` failures |
| `E2E_RUN_ID` | random | label put in every generated email, to find one run's data |

## What the support library gives you (`tests/e2e/wfe2e/`)

| | |
|---|---|
| `client` fixture | `httpx.Client` on the gateway, TLS verified against the dev cert |
| `unique_user` fixture | factory: `user = unique_user("smoke")`; `user.register_payload()`, `user.login_payload()` |
| `wait_until(pred, timeout, desc, logs=())` | poll until `pred()` is truthy and return it; on timeout raise with `desc`, the last value/error and log tails. `timeout=None` = hop budget |
| `db_row(service, sql, params)` / `db_rows` | **read-only** query (`service` = `auth`, `user`, ...; the session is read-only server side) |
| `es_doc(index, id)` / `es_search(index, body)` | Elasticsearch `_source` (or `None` / `[]`) |
| `mailpit_messages(to)` | messages addressed to an address |

## Write a journey

A journey is one user story through the gateway, asserted on its effects. Skeleton:

```python
@pytest.mark.journey
@pytest.mark.kafka
def test_publish_makes_title_searchable(client, unique_user):
    user = unique_user("pub")                                   # 1. unique data
    ...                                                         # 2. drive it through the gateway
    doc = wait_until(lambda: es_doc("content", content_id),     # 3. wait for the async hop, bounded
                     timeout=None, desc="content.published -> search-service -> ES",
                     logs=("search-service",))
    assert doc["title"] == title                                # 4. assert the observable effect
```

### The rules

1. **Unique data.** Every test creates its own users and content (`unique_user`, per-test slugs).
   No shared mutable fixtures, no ordering between tests, no database cleanup: the suite must be
   safe to run twice against the same stack and in parallel.
2. **No sleeps.** Never `time.sleep`. Every asynchronous hop (Kafka consumer, ES refresh) goes
   through `wait_until` with a description that names the hop. No retry-until-green on assertions.
3. **Assert observable effects, not "it returned 2xx".** A status code alone passed against a
   completely broken build before (AGENTS.md 19.1). Assert the row, the document, the message, the
   refused follow-up request. Assert the content (`len(...) == 1`, then the fields), not the absence of an error.
4. **Prove the test can fail.** Before you commit, break the feature on purpose (stop the
   consumer, point at the wrong audience, revert the fix), run the test, read WHY it is red (the
   message must name the real defect), restore, run green. Put the break in the test docstring and
   the output in the PR (AGENTS.md 19.1, 28b).
5. **No skips, no `xfail` to hide a flake.** The only permitted `xfail` is
   `xfail(strict=True, reason="<bug>, see <issue/PR>")` on ONE assertion-sized test for a known,
   filed bug: strict, so it turns red the moment the bug is fixed and you delete the marker.
6. **Do not reach into services.** Talk to the gateway; read state from the database/ES/Mailpit.
   Writing to a service database from a test is not allowed (`db_row` is read-only; keep it so).

### Rate limits

The host stack runs an E2E profile with raised limits (`HS_E2E_LIMITS=1`, the default) because one
journey makes more `/auth/*` calls than the shipped limit (5 per 60 s per IP) allows. A test of
the limit itself is marked `shipped_limits` and needs `HS_E2E_LIMITS=0`.

## Markers

`smoke` (fast, run first), `journey`, `kafka`, `es`, `mail`, `slow`, `shipped_limits`.
Markers are strict (`--strict-markers`): add new ones to `tests/e2e/pytest.ini`. Select with `-m`,
e.g. `pytest tests/e2e -m "journey and not slow"`.

## CI

`.github/workflows/e2e.yml` builds the compose stack and bootstraps schemas, one stack per suite:

| When | Suites |
|---|---|
| pull request to `main` | `smoke`: `pytest tests/e2e -m smoke` |
| push to `main`, nightly, `workflow_dispatch` | in parallel: `identity`, `catalog`, `commerce` (every other file under `tests/e2e`), `shipped-limits` (`-m shipped_limits`, without the raised limits), `browser` (`apps/web/e2e-real`) |

It is **advisory** (a red run does not block merging) until it has been green about 10 consecutive
runs without flakes, then it becomes a required check.

A failed run on `main` opens or updates one issue labelled `e2e-red`; the next green full run closes it.

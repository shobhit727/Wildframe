"""Upload journeys: creator uploads a file to object storage (MinIO) through uploads-service.

Asserted on effects: the object bytes in MinIO, the session row, the ``content.uploaded`` outbox row, never just a 200.
Runs against an uploads-service with ``STORAGE_BACKEND=s3`` (compose ``e2e`` overlay of #1231, or
``scripts/e2e/private-instances.sh``); see ``commerce_support`` for E2E_UPLOADS_URL / E2E_S3_*.

Not covered, and why: that the event reaches Kafka. Reading ``content.uploaded`` needs a Kafka login for the test
and the test suite has none (it must not borrow a service's credentials); and the compose uploads-service has no
``EVENT_PUBLISHER=kafka`` (default ``memory``), so see the PR body for that defect.

Proven able to fail (AGENTS.md 19.1): see the PR body (uploads started with STORAGE_BACKEND=stub; a scratch copy
that stores the client's filename in the key).
"""

from __future__ import annotations

import hashlib
import re
import uuid

import boto3
import httpx
import pytest
from botocore.client import Config
from botocore.exceptions import ClientError

from commerce_support import (
    S3_ACCESS_KEY,
    S3_BUCKET,
    S3_ENDPOINT,
    S3_SECRET_KEY,
    UPLOADS_URL,
    Account,
    register,
)
from wfe2e import SETTINGS, db_row, db_rows, wait_until

pytestmark = [pytest.mark.uploads, pytest.mark.journey]
API = "/api/v1/uploads"


@pytest.fixture(scope="module")
def uploads():
    with httpx.Client(base_url=UPLOADS_URL, timeout=SETTINGS.request_timeout) as c:
        yield c


@pytest.fixture(scope="module")
def s3():
    return boto3.client(
        "s3",
        endpoint_url=S3_ENDPOINT,
        aws_access_key_id=S3_ACCESS_KEY,
        aws_secret_access_key=S3_SECRET_KEY,
        region_name="us-east-1",
        config=Config(
            s3={"addressing_style": "path"},
            retries={"max_attempts": 1},
            connect_timeout=5,
            read_timeout=10,
        ),
    )


def _begin(
    uploads: httpx.Client,
    acct: Account,
    data: bytes,
    filename: str = "clip.mp4",
    *,
    checksum: str | None = None,
):
    body = {
        "creator_id": acct.user_id,
        "filename": filename,
        "mime": "video/mp4",
        "size_bytes": len(data),
        "checksum_sha256": checksum or hashlib.sha256(data).hexdigest(),
    }
    return uploads.post(f"{API}/sessions", json=body, headers=acct.headers)


def _put_chunk(uploads: httpx.Client, acct: Account, session: dict, data: bytes) -> None:
    target = session["uploads"][0]
    put = httpx.request(
        target["method"],
        target["upload_url"],
        content=data,
        headers=target.get("headers") or {},
        timeout=30,
    )
    assert (
        put.status_code == 200
    ), f"presigned PUT to object storage failed: {put.status_code} {put.text[:200]}"
    reg = uploads.post(
        f"{API}/sessions/{session['session_id']}/chunks",
        json={"index": 0, "etag": put.headers.get("etag")},
        headers=acct.headers,
    )
    assert reg.status_code == 200 and reg.json()["received"] is True, reg.text


def _object(s3, key: str):
    try:
        return s3.get_object(Bucket=S3_BUCKET, Key=key)
    except ClientError as exc:
        if exc.response["Error"]["Code"] in ("NoSuchKey", "404"):
            return None
        raise


@pytest.mark.smoke
def test_upload_lands_in_minio_and_emits_exactly_one_event(client, uploads, s3):
    acct = register(client, "uploader")
    data = (uuid.uuid4().bytes * 4096)[:50_000]  # 50 kB of unique bytes
    r = _begin(uploads, acct, data)
    assert r.status_code == 200, r.text
    session = r.json()
    sid = session["session_id"]
    assert session["total_chunks"] == 1
    # nothing is in storage before the bytes are sent
    assert _object(s3, session["uploads"][0]["storage_key"]) is None
    _put_chunk(uploads, acct, session, data)

    done = uploads.post(f"{API}/sessions/{sid}/complete", headers=acct.headers)
    assert done.status_code == 200, done.text
    final = done.json()
    assert (
        final["status"] == "complete"
        and final["checksum_sha256"] == hashlib.sha256(data).hexdigest()
    )
    # --- the object really exists in MinIO, byte for byte
    obj = _object(s3, final["storage_key"])
    assert obj is not None, f"{final['storage_key']} is not in bucket {S3_BUCKET}"
    assert (
        obj["Body"].read() == data
        and obj["ContentType"] == "video/mp4"
        and obj["ContentLength"] == len(data)
    )
    # --- the session row agrees
    row = db_row(
        "uploads",
        "select status, storage_key, size_bytes, uploaded_chunks from upload_sessions where id = %s",
        (sid,),
    )
    assert (
        row["status"].lower() == "complete"
        and row["storage_key"] == final["storage_key"]
        and row["uploaded_chunks"] == 1
    )
    # --- completing again (a client retry) must not enqueue a second event
    again = uploads.post(f"{API}/sessions/{sid}/complete", headers=acct.headers)
    assert again.status_code == 200 and again.json()["status"] == "complete"
    # --- exactly one content.uploaded outbox row for this upload, carrying the verified metadata, and it drains
    outbox = wait_until(
        lambda: (
            lambda rows: (
                rows
                if rows and all(str(x["status"]).lower() == "dispatched" for x in rows)
                else None
            )
        )(
            db_rows(
                "uploads",
                "select topic, event_key, status, payload from outbox_events where event_key = %s",
                (sid,),
            )
        ),
        timeout=30,
        desc="uploads outbox drain loop dispatches the content.uploaded row",
    )
    assert len(outbox) == 1, outbox
    event = outbox[0]
    assert event["topic"] == "content.uploaded"
    assert event["payload"]["session_id"] == sid and event["payload"]["creator_id"] == acct.user_id
    assert event["payload"]["storage_key"] == final["storage_key"] and event["payload"][
        "size_bytes"
    ] == len(data)


def test_concurrent_completes_enqueue_one_event(client, uploads, s3):
    """A client double-clicking 'complete' (two requests racing) still yields one outbox row."""
    from concurrent.futures import ThreadPoolExecutor

    acct = register(client, "racer")
    data = uuid.uuid4().bytes * 512
    session = _begin(uploads, acct, data).json()
    _put_chunk(uploads, acct, session, data)

    def complete(_):
        with httpx.Client(base_url=UPLOADS_URL, timeout=60) as c:
            return c.post(
                f"{API}/sessions/{session['session_id']}/complete", headers=acct.headers
            ).status_code

    with ThreadPoolExecutor(6) as pool:
        codes = list(pool.map(complete, range(6)))
    assert set(codes) == {200}, codes
    rows = db_rows(
        "uploads", "select 1 from outbox_events where event_key = %s", (session["session_id"],)
    )
    assert len(rows) == 1, f"{len(rows)} content.uploaded rows for one upload"


@pytest.mark.parametrize(
    "filename", ["../../etc/passwd", "a/../../b.mp4", "/abs/evil.mp4", "..\\..\\win.mp4", "..", ""]
)
def test_path_traversal_filenames_never_reach_the_storage_key(client, uploads, s3, filename):
    acct = register(client, "trav")
    data = uuid.uuid4().bytes * 64
    r = _begin(uploads, acct, data, filename)
    if filename in ("..", ""):
        assert (
            r.status_code == 400
        ), f"degenerate name {filename!r} accepted: {r.status_code} {r.text}"
        return
    # a name that still has a basename is neutralised (kept for display only), never rejected and never used as a key
    assert r.status_code == 200, r.text
    session = r.json()
    sid = session["session_id"]
    keys = [u["storage_key"] for u in session["uploads"]]
    assert all(re.fullmatch(rf"uploads/{sid}/(final|chunk-\d+)", k) for k in keys), keys
    stored = db_row("uploads", "select filename from upload_sessions where id = %s", (sid,))[
        "filename"
    ]
    assert "/" not in stored and "\\" not in stored and not stored.startswith("."), stored
    _put_chunk(uploads, acct, session, data)
    assert uploads.post(f"{API}/sessions/{sid}/complete", headers=acct.headers).status_code == 200
    # only the session's own key was written: nothing outside uploads/, nothing named after the client's file
    listed = [
        o["Key"]
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=S3_BUCKET)
        for o in page.get("Contents", [])
    ]
    assert f"uploads/{sid}/final" in listed
    assert [k for k in listed if not k.startswith("uploads/")] == [], listed
    assert [
        k for k in listed if k.endswith(("passwd", "evil.mp4", "b.mp4", "win.mp4"))
    ] == [], listed


def test_upload_refuses_foreign_sessions_and_a_wrong_checksum(client, uploads, s3):
    owner, other = register(client, "owner"), register(client, "intruder")
    data = uuid.uuid4().bytes * 256
    # cannot open a session for someone else's creator id
    assert _begin(uploads, other, data).status_code == 200
    body = {
        "creator_id": owner.user_id,
        "filename": "x.mp4",
        "mime": "video/mp4",
        "size_bytes": len(data),
    }
    assert uploads.post(f"{API}/sessions", json=body, headers=other.headers).status_code == 403
    # cannot see or finish someone else's session (404, not 403: existence is not leaked)
    session = _begin(uploads, owner, data).json()
    sid = session["session_id"]
    assert uploads.get(f"{API}/sessions/{sid}", headers=other.headers).status_code == 404
    assert uploads.post(f"{API}/sessions/{sid}/complete", headers=other.headers).status_code == 404
    # no token, no session
    assert uploads.post(f"{API}/sessions", json=body).status_code == 401

    # a declared checksum that does not match the stored bytes blocks completion and the event
    bad = _begin(
        uploads, owner, data, checksum=hashlib.sha256(b"something else").hexdigest()
    ).json()
    _put_chunk(uploads, owner, bad, data)
    refused = uploads.post(f"{API}/sessions/{bad['session_id']}/complete", headers=owner.headers)
    assert refused.status_code == 409 and "checksum" in refused.text, refused.text
    assert (
        db_rows("uploads", "select 1 from outbox_events where event_key = %s", (bad["session_id"],))
        == []
    )
    assert (
        db_row("uploads", "select status from upload_sessions where id = %s", (bad["session_id"],))[
            "status"
        ].lower()
        != "complete"
    )

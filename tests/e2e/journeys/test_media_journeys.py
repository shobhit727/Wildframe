"""media-pipeline journeys: start a job for an uploaded file, read its stage log, idempotency, authz, real transcode.

Two targets:
* the gateway -> media-pipeline of the stack (compose default: ``MEDIA_PIPELINE_ADAPTERS=stub``, every external port is
  an in-process stub): asserts the state machine, the stage audit trail and the job row;
* ``E2E_MEDIA_FFMPEG_URL``: a media-pipeline started with ``MEDIA_PIPELINE_ADAPTERS=ffmpeg``
  (``scripts/e2e/private-instances.sh``), fed a real clip generated with ffmpeg and uploaded to MinIO.

Proven able to fail (AGENTS.md 19.1): see the PR body.
"""

from __future__ import annotations

import shutil
import subprocess
import uuid

import httpx
import pytest

from commerce_support import MEDIA_FFMPEG_URL, UPLOADS_URL, media_api, register
from wfe2e import SETTINGS, db_row, db_rows

pytestmark = pytest.mark.journey
STAGES = [
    "quarantine_store",
    "virus_scan",
    "metadata_extract",
    "thumbnail_generate",
    "audio_extract",
    "subtitle_extract",
    "ffmpeg_multi_bitrate_encode",
    "hls_package",
    "dash_package",
    "s3_upload",
    "cdn_invalidate",
]


def _start_body(sid: str, key: str | None = None, idem: str | None = None) -> dict:
    return {
        "content_id": str(uuid.uuid4()),
        "upload_session_id": sid,
        "storage_key": key or f"uploads/{sid}/final",
        "idempotency_key": idem or f"e2e-{sid}",
    }


def test_job_runs_every_stage_in_order_and_is_idempotent(client):
    acct = register(client, "media")
    client, GATEWAY_PIPELINE = media_api(client)
    sid = str(uuid.uuid4())
    body = _start_body(sid)
    r = client.post(f"{GATEWAY_PIPELINE}/jobs/{sid}/start", json=body, headers=acct.headers)
    assert r.status_code == 200, r.text
    job = r.json()
    assert job["status"] == "completed" and job["error"] is None and job["retries"] == 0, job
    assert set(job["stage_versions"]) == set(STAGES)

    detail = client.get(f"{GATEWAY_PIPELINE}/jobs/{job['job_id']}", headers=acct.headers)
    assert detail.status_code == 200, detail.text
    log = detail.json()["stage_log"]
    assert [e["stage"] for e in log] == STAGES and {e["status"] for e in log} == {"success"}, log
    row = db_row(
        "media", "select status, content_id from pipeline_jobs where id = %s", (job["job_id"],)
    )
    assert (
        row is not None
        and str(row["status"]).lower().endswith("completed")
        and str(row["content_id"]) == job["content_id"]
    )

    # the same idempotency key must not create a second job
    again = client.post(f"{GATEWAY_PIPELINE}/jobs/{sid}/start", json=body, headers=acct.headers)
    assert again.status_code == 200 and again.json()["job_id"] == job["job_id"], again.text
    assert (
        len(db_rows("media", "select 1 from pipeline_jobs where upload_session_id = %s", (sid,)))
        == 1
    )


def test_job_belongs_to_its_creator(client):
    owner, stranger = register(client, "jobowner"), register(client, "jobstranger")
    client, GATEWAY_PIPELINE = media_api(client)
    sid = str(uuid.uuid4())
    job = client.post(
        f"{GATEWAY_PIPELINE}/jobs/{sid}/start", json=_start_body(sid), headers=owner.headers
    ).json()
    assert (
        client.get(f"{GATEWAY_PIPELINE}/jobs/{job['job_id']}", headers=stranger.headers).status_code
        == 404
    )
    assert client.get(f"{GATEWAY_PIPELINE}/jobs/{job['job_id']}").status_code == 401
    assert (
        client.post(f"{GATEWAY_PIPELINE}/jobs/{sid}/start", json=_start_body(sid)).status_code
        == 401
    )


def _make_clip(path: str) -> bytes:
    """A 1 s, 160x120 H.264 + AAC test clip generated with the local ffmpeg (no fixtures in git)."""
    assert shutil.which("ffmpeg"), "ffmpeg is required on the machine running the E2E suite"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=160x120:rate=12:duration=1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            path,
        ],
        check=True,
        timeout=60,
    )
    with open(path, "rb") as fh:
        return fh.read()


@pytest.mark.slow
@pytest.mark.xfail(
    strict=True,
    reason="the pipeline cannot transcode an uploaded object: quarantine_store never copies the "
    'object out of storage ("the bytes are assumed present"), virus_scan needs a clamd module/daemon the image '
    "does not have, and s3_upload is a non-durable stub, so a real-adapter job fails at virus_scan (see #1000)",
)
def test_uploaded_clip_is_transcoded_to_hls(client, tmp_path):
    import hashlib

    acct = register(client, "transcode")
    clip = _make_clip(str(tmp_path / "clip.mp4"))
    with httpx.Client(base_url=UPLOADS_URL, timeout=60) as uploads:
        body = {
            "creator_id": acct.user_id,
            "filename": "clip.mp4",
            "mime": "video/mp4",
            "size_bytes": len(clip),
            "checksum_sha256": hashlib.sha256(clip).hexdigest(),
        }
        session = uploads.post("/api/v1/uploads/sessions", json=body, headers=acct.headers).json()
        target = session["uploads"][0]
        put = httpx.request(
            target["method"],
            target["upload_url"],
            content=clip,
            headers=target.get("headers") or {},
        )
        assert put.status_code == 200, put.text
        assert (
            uploads.post(
                f"/api/v1/uploads/sessions/{session['session_id']}/chunks",
                json={"index": 0, "etag": put.headers.get("etag")},
                headers=acct.headers,
            ).status_code
            == 200
        )
        done = uploads.post(
            f"/api/v1/uploads/sessions/{session['session_id']}/complete", headers=acct.headers
        )
        assert done.status_code == 200, done.text
        key = done.json()["storage_key"]

    with httpx.Client(base_url=MEDIA_FFMPEG_URL, timeout=300) as media:
        sid = session["session_id"]
        r = media.post(
            f"/api/v1/pipeline/jobs/{sid}/start", json=_start_body(sid, key), headers=acct.headers
        )
        assert r.status_code == 200, r.text
        job = r.json()
        assert (
            job["status"] == "completed"
        ), f"transcode of an uploaded clip ended {job['status']}: {job['error']}"

"""EMULATED: a multipart upload with boto3 against moto, not against AWS.

moto stores the objects. It does not evaluate these bucket policies, so each
request the SDK is about to send is turned into condition keys from its real
headers and checked with policy_eval. It does not show what KMS refuses, how S3
fills condition keys, or that a signed length is enforced.
"""

from __future__ import annotations

import boto3
import pytest
from conftest import BUCKETS, KEYS, ROLES
from policy_eval import denied_by
from test_media_policies import ctx

moto = pytest.importorskip("moto")  # CI installs it; see the terraform job

PART = b"x" * (5 * 1024 * 1024)
HEADERS = {
    "x-amz-server-side-encryption": "s3:x-amz-server-side-encryption",
    "x-amz-server-side-encryption-aws-kms-key-id": (
        "s3:x-amz-server-side-encryption-aws-kms-key-id"
    ),
    "If-None-Match": "s3:if-none-match",
}


def client(statements, role, bucket, seen):
    s3 = boto3.client("s3", region_name="us-east-1")

    def check(request, event_name, **_):
        operation = event_name.split(".")[-1]
        if operation == "CreateBucket":
            return
        context = ctx(role)
        for header, key in HEADERS.items():
            if header in request.headers:
                value = request.headers[header]
                context[key] = value.decode() if isinstance(value, bytes) else value
        completes = operation in ("PutObject", "CompleteMultipartUpload")
        context["s3:ObjectCreationOperation"] = str(completes).lower()
        seen[operation] = {k.lower() for k in request.headers}
        resource = f"{BUCKETS[bucket]}/studio-a/film.mov"
        hits = denied_by(statements, "s3:PutObject", resource, context)
        if hits:
            raise PermissionError(f"{operation}: {hits}")

    s3.meta.events.register("before-sign.s3", check)
    return s3


def upload(s3, **create):
    target = {"Bucket": "wf-emu", "Key": "studio-a/film.mov"}
    upload_id = s3.create_multipart_upload(**target, ChecksumAlgorithm="SHA256", **create)[
        "UploadId"
    ]
    parts = []
    for number in (1, 2):
        sent = s3.upload_part(
            **target,
            UploadId=upload_id,
            PartNumber=number,
            Body=PART,
            ChecksumAlgorithm="SHA256",
        )
        parts.append(
            {"PartNumber": number, "ETag": sent["ETag"], "ChecksumSHA256": sent["ChecksumSHA256"]}
        )
    return target, upload_id, {"Parts": parts}


@pytest.fixture(autouse=True)
def emulator(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    with moto.mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="wf-emu")
        yield


STUDIO_KEY = {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": KEYS["studio-a"]}


def test_intake_upload_passes_and_parts_name_no_key(media):
    seen: dict = {}
    s3 = client(media["bucket_policies"]["intake"], ROLES["signer"], "intake", seen)
    target, upload_id, parts = upload(s3, **STUDIO_KEY)
    s3.complete_multipart_upload(**target, UploadId=upload_id, MultipartUpload=parts)

    assert "x-amz-server-side-encryption" in seen["CreateMultipartUpload"]
    assert not any("server-side-encryption" in h for h in seen["UploadPart"])
    # Object Lock needs a checksum on every part.
    assert "x-amz-sdk-checksum-algorithm" in seen["UploadPart"]


def test_wrong_key_is_refused_when_the_upload_is_created(media):
    s3 = client(media["bucket_policies"]["intake"], ROLES["signer"], "intake", {})
    with pytest.raises(PermissionError, match="DenyForeignKey"):
        upload(s3, ServerSideEncryption="aws:kms", SSEKMSKeyId=KEYS["studio-b"])


def test_vault_completes_only_with_if_none_match(media):
    s3 = client(media["bucket_policies"]["vault"], ROLES["check"], "vault", {})
    target, upload_id, parts = upload(s3, **STUDIO_KEY)
    with pytest.raises(PermissionError, match="DenyOverwrite"):
        s3.complete_multipart_upload(**target, UploadId=upload_id, MultipartUpload=parts)
    s3.complete_multipart_upload(
        **target, UploadId=upload_id, MultipartUpload=parts, IfNoneMatch="*"
    )

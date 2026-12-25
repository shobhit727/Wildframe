"""Every Deny rule of the media buckets and keys, evaluated on the planned JSON."""

from __future__ import annotations

from fnmatch import fnmatchcase

import pytest
from conftest import (
    BUCKETS,
    ENDPOINT,
    KEYS,
    OUTPUT_BUCKET,
    OUTPUT_KEY,
    OWNER,
    REKEY,
    ROLES,
)
from policy_eval import denied_by

SSE = "s3:x-amz-server-side-encryption"
SSE_KEY = "s3:x-amz-server-side-encryption-aws-kms-key-id"
ADMIN = "arn:aws:iam::222222222222:role/admin"


def ctx(role: str, **extra) -> dict:
    base = {
        "aws:PrincipalArn": role,
        "aws:SecureTransport": "true",
        "s3:TlsVersion": "1.3",
        "aws:SourceVpce": ENDPOINT,
        "aws:PrincipalIsAWSService": "false",
    }
    return base | {k.replace("__", ":").replace("_", "-"): v for k, v in extra.items()}


def kms(key: str) -> dict:
    return {SSE: "aws:kms", SSE_KEY: key}


def obj(bucket: str, key: str = "studio-a/title/master.mov") -> str:
    return f"{BUCKETS[bucket]}/{key}"


WRITER = {"intake": "signer", "vault": "check", "review": "encode"}


def put(media, bucket, context, key="studio-a/title/master.mov"):
    return denied_by(media["bucket_policies"][bucket], "s3:PutObject", obj(bucket, key), context)


@pytest.mark.parametrize("bucket", ["intake", "vault", "review"])
class TestUploads:
    def base(self, bucket, **extra):
        context = ctx(ROLES[WRITER[bucket]])
        if bucket == "vault":
            context["s3:ObjectCreationOperation"] = "false"
        return context | extra

    def test_multipart_requests_are_not_refused(self, media, bucket):
        # CreateMultipartUpload names the studio key; UploadPart names nothing.
        assert put(media, bucket, self.base(bucket) | kms(KEYS["studio-a"])) == []
        assert put(media, bucket, self.base(bucket)) == []

    @pytest.mark.parametrize(
        ("headers", "sid"),
        [
            ({SSE: "AES256"}, "DenyOtherEncryption"),
            ({SSE: "aws:kms"}, "DenyKmsWithoutKeyId"),
            (kms("arn:aws:kms:us-east-1:999999999999:key/foreign"), "DenyForeignKey0"),
            (kms(KEYS["studio-b"]), "DenyForeignKey0"),
            ({"s3:x-amz-server-side-encryption-customer-algorithm": "AES256"}, "DenySseC"),
        ],
    )
    def test_wrong_encryption_is_refused(self, media, bucket, headers, sid):
        assert sid in put(media, bucket, self.base(bucket) | headers)

    def test_each_studio_prefix_takes_only_its_own_key(self, media, bucket):
        key = "studio-b/title/master.mov"
        context = self.base(bucket) | kms(KEYS["studio-a"])
        assert put(media, bucket, context, key) == ["DenyForeignKey1"]
        assert put(media, bucket, self.base(bucket) | kms(KEYS["studio-b"]), key) == []

    def test_prefix_without_a_key_is_refused(self, media, bucket):
        context = self.base(bucket) | kms(KEYS["studio-a"])
        assert "DenyUnknownPrefix" in put(media, bucket, context, "other/x")

    def test_transport_and_signature(self, media, bucket):
        for extra, sid in [
            ({"aws:SecureTransport": "false"}, "DenyInsecureTransport"),
            ({"s3:TlsVersion": "1.1"}, "DenyOldTls"),
            ({"s3:signatureAge": "900001"}, "DenyOldSignature"),
            ({"s3:signatureversion": "AWS"}, "DenySignatureV2"),
        ]:
            assert sid in put(media, bucket, self.base(bucket) | extra)
        assert put(media, bucket, self.base(bucket, **{"s3:signatureAge": "899999"})) == []

    def test_only_the_writer_writes_and_admins_cannot_read(self, media, bucket):
        assert "DenyWriteExceptWriters" in put(media, bucket, ctx(ADMIN))
        for action in ("s3:GetObject", "s3:GetObjectVersion"):
            hits = denied_by(media["bucket_policies"][bucket], action, obj(bucket), ctx(ADMIN))
            assert "DenyReadExceptReaders" in hits

    def test_key_of_an_object_cannot_be_changed(self, media, bucket):
        action = "s3:UpdateObjectEncryption"
        statements = media["bucket_policies"][bucket]
        assert "DenyObjectEncryptionChange" in denied_by(
            statements, action, obj(bucket), ctx(ADMIN)
        )
        assert denied_by(statements, action, obj(bucket), ctx(REKEY)) == []


def test_header_must_be_present_form_would_break_multipart():
    """Why no rule requires the header: both usual forms refuse UploadPart."""
    for condition in (
        {"Null": {SSE_KEY: "true"}},
        {"StringNotLikeIfExists": {SSE_KEY: KEYS["studio-a"]}},
    ):
        statement = {
            "Sid": "Strict",
            "Effect": "Deny",
            "Action": "s3:PutObject",
            "Resource": "*",
            "Condition": condition,
        }
        upload_part = ctx(ROLES["signer"])
        assert denied_by([statement], "s3:PutObject", obj("intake"), upload_part) == ["Strict"]


def test_vault_never_overwrites_but_multipart_works(media):
    complete = ctx(ROLES["check"]) | {"s3:ObjectCreationOperation": "true"}
    assert "DenyOverwrite" in put(media, "vault", complete)
    assert put(media, "vault", complete | {"s3:if-none-match": "*"}) == []


@pytest.mark.parametrize("bucket", ["vault", "review"])
def test_vpc_only_with_replication_exempt(media, bucket):
    statements = media["bucket_policies"][bucket]
    outside = {"aws:SourceVpce": None}
    reader = ROLES["check" if bucket == "vault" else "preview"]
    hits = denied_by(statements, "s3:GetObject", obj(bucket), ctx(reader) | outside)
    assert hits == ["DenyObjectAccessOutsideVpc"]
    other = ctx(reader) | {"aws:SourceVpce": "vpce-other"}
    assert denied_by(statements, "s3:ListBucket", BUCKETS[bucket], other) == ["DenyListOutsideVpc"]
    # Terraform, outside the VPC, must still manage the bucket itself.
    for action in ("s3:PutBucketPolicy", "s3:GetObjectLockConfiguration"):
        assert denied_by(statements, action, BUCKETS[bucket], ctx(ADMIN) | outside) == []
    owner = ctx(OWNER) | outside
    assert denied_by(statements, "s3:ListBucketVersions", BUCKETS[bucket], owner) == []
    if bucket == "vault":
        replication = ctx(ROLES["replication"]) | outside
        action = "s3:GetObjectVersionForReplication"
        assert denied_by(statements, action, obj(bucket), replication) == []


@pytest.mark.parametrize("bucket", ["vault", "replica"])
def test_locked_objects_cannot_be_deleted_or_shortened(media, bucket):
    statements = media["bucket_policies"][bucket]
    for role in [ADMIN, OWNER, REKEY, *ROLES.values()]:
        hits = denied_by(statements, "s3:DeleteObjectVersion", obj(bucket), ctx(role))
        assert "DenyVersionDelete" in hits, role
    for action in ("s3:PutObjectRetention", "s3:BypassGovernanceRetention"):
        for role in [ADMIN, OWNER, *ROLES.values()]:
            assert "DenyRetentionChange" in denied_by(statements, action, obj(bucket), ctx(role))


def test_legal_hold_is_set_by_promotion_and_released_by_nobody_else(media):
    statements = media["bucket_policies"]["vault"]
    on = {"s3:object-lock-legal-hold": "ON"}
    off = {"s3:object-lock-legal-hold": "OFF"}
    action = "s3:PutObjectLegalHold"
    assert denied_by(statements, action, obj("vault"), ctx(ROLES["promotion"]) | on) == []
    assert denied_by(statements, action, obj("vault"), ctx(ROLES["promotion"]) | off)
    assert denied_by(statements, action, obj("vault"), ctx(ADMIN) | on)


def test_replica_is_not_readable(media):
    for role in [ADMIN, OWNER, *ROLES.values()]:
        statements = media["bucket_policies"]["replica"]
        assert "DenyRead" in denied_by(statements, "s3:GetObject", obj("replica"), ctx(role))


USE_ACTIONS = (
    "kms:Decrypt",
    "kms:Encrypt",
    "kms:ReEncryptFrom",
    "kms:ReEncryptTo",
    "kms:GenerateDataKey",
    "kms:GenerateDataKeyWithoutPlaintext",
    "kms:CreateGrant",
)


@pytest.mark.parametrize(
    "kind", ["studio_key_policies", "replica_key_policies", "closed_key_policies"]
)
def test_administration_cannot_use_or_grant_a_key(media, kind):
    for statements in media[kind].values():
        for statement in statements:
            if statement["Sid"] != "Administration":
                continue
            granted = [
                use
                for use in USE_ACTIONS
                if any(fnmatchcase(use, pattern) for pattern in statement["Action"])
            ]
            assert granted == []


def test_studio_key_use_is_narrow(media):
    statements = media["studio_key_policies"]["studio-a"]
    for statement in statements:
        if statement["Effect"] != "Allow":
            continue
        principal = statement["Principal"]["AWS"]
        if statement["Sid"] == "Administration":
            continue
        assert principal in [*ROLES.values(), REKEY]  # no person, no CloudFront
        condition = statement["Condition"]
        assert condition["StringEquals"] == {"kms:ViaService": "s3.us-east-1.amazonaws.com"}
        for arn in condition["StringLike"]["kms:EncryptionContext:aws:s3:arn"]:
            assert arn.endswith("/studio-a/*")


def test_only_the_owner_stops_a_key_and_deletion_waits_30_days(media):
    statements = media["studio_key_policies"]["studio-a"]
    for action in ("kms:DisableKey", "kms:ScheduleKeyDeletion"):
        for each in (statements, media["replica_key_policies"]["studio-a"]):
            assert "DenyKeyStopExceptOwner" in denied_by(each, action, "*", ctx(ADMIN))
    assert denied_by(statements, "kms:DisableKey", "*", ctx(OWNER)) == []
    short = ctx(OWNER) | {"kms:ScheduleKeyDeletionPendingWindowInDays": "7"}
    assert denied_by(statements, "kms:ScheduleKeyDeletion", "*", short) == [
        "DenyShortDeletionWindow"
    ]


def test_default_keys_have_no_user(media):
    for statements in media["closed_key_policies"].values():
        assert [s["Sid"] for s in statements] == ["Administration"]


@pytest.mark.parametrize(
    ("headers", "sid"),
    [
        ({SSE: "AES256"}, "DenyOtherEncryption"),
        ({SSE: "aws:kms"}, "DenyKmsWithoutKeyId"),
        (kms("arn:aws:kms:us-east-1:999999999999:key/x"), "DenyForeignKey"),
        ({"aws:SecureTransport": "false"}, "DenyInsecureTransport"),
        ({"s3:TlsVersion": "1.0"}, "DenyOldTls"),
        ({"s3:x-amz-server-side-encryption-customer-algorithm": "AES256"}, "DenySseC"),
    ],
)
def test_output_bucket(output_statements, headers, sid):
    resource = f"{OUTPUT_BUCKET}/v/1.m3u8"
    ok = ctx(ADMIN)
    assert denied_by(output_statements, "s3:PutObject", resource, ok) == []
    assert denied_by(output_statements, "s3:PutObject", resource, ok | kms(OUTPUT_KEY)) == []
    assert sid in denied_by(output_statements, "s3:PutObject", resource, ok | headers)

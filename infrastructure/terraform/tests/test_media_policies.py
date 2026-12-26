"""Every Deny rule of the media buckets and keys, evaluated on the planned JSON."""

from __future__ import annotations

import json
import sys
from fnmatch import fnmatchcase
from pathlib import Path

import pytest
from conftest import (
    BUCKETS,
    ENDPOINT,
    KEYS,
    LOCK_ADMIN,
    LOGS_BUCKET,
    OUTPUT_BUCKET,
    OUTPUT_KEY,
    OWNER,
    REKEY,
    ROLES,
    STOPPER,
    plan_media,
)
from policy_eval import denied_by

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import key_emergency  # noqa: E402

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
    admin = ctx(LOCK_ADMIN) | outside
    assert denied_by(statements, "s3:ListBucketVersions", BUCKETS[bucket], admin) == []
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


def test_only_root_deletes_a_key_and_administrators_may_disable(media):
    statements = media["studio_key_policies"]["studio-a"]
    root = ctx("arn:aws:iam::222222222222:root")
    for each in (statements, media["replica_key_policies"]["studio-a"]):
        assert denied_by(each, "kms:DisableKey", "*", ctx(ADMIN)) == []
        for role in (ADMIN, OWNER, STOPPER):
            hits = denied_by(each, "kms:ScheduleKeyDeletion", "*", ctx(role))
            assert "DenyKeyDeletionExceptRoot" in hits
    short = root | {"kms:ScheduleKeyDeletionPendingWindowInDays": "7"}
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


def granted(statements: list[dict], action: str, resource: str) -> bool:
    """An identity policy grants the request: some Allow matches and no Deny does."""
    allowed = any(
        s["Effect"] == "Allow"
        and any(fnmatchcase(action, a) for a in s["Action"])
        and any(fnmatchcase(resource, r) for r in s["Resource"])
        for s in statements
    )
    return allowed and not denied_by(statements, action, resource, {})


class TestReEncryptionRole:
    """Each batch job of the runbook, against the actions its AWS page lists."""

    MANIFEST = f"{LOGS_BUCKET}/rekey/vault.csv"

    @pytest.mark.parametrize(
        ("job", "action", "resource"),
        [
            ("retention", "s3:GetBucketObjectLockConfiguration", BUCKETS["vault"]),
            ("retention", "s3:PutObjectRetention", obj("vault")),
            ("retention", "s3:BypassGovernanceRetention", obj("vault")),
            ("legal hold", "s3:GetBucketObjectLockConfiguration", BUCKETS["vault"]),
            ("legal hold", "s3:PutObjectLegalHold", obj("vault")),
            *[
                ("encryption", action, obj(bucket))
                for bucket in ("intake", "vault", "review")
                for action in ("s3:GetObject", "s3:GetObjectVersion", "s3:UpdateObjectEncryption")
            ],
            *[
                ("encryption", action, KEYS["studio-a"])
                for action in (
                    "kms:Decrypt",
                    "kms:Encrypt",
                    "kms:GenerateDataKey",
                    "kms:ReEncryptFrom",
                )
            ],
            ("manifest", "s3:GetObject", MANIFEST),
            ("manifest", "s3:GetObjectVersion", MANIFEST),
            ("report", "s3:PutObject", f"{LOGS_BUCKET}/rekey/report.csv"),
        ],
    )
    def test_job_has_its_actions(self, media, job, action, resource):
        assert granted(media["identity_policies"]["rekey"], action, resource), job

    def test_it_writes_no_media_and_deletes_nothing(self, media):
        statements = media["identity_policies"]["rekey"]
        for action in ("s3:PutObject", "s3:DeleteObject", "s3:DeleteObjectVersion"):
            assert not granted(statements, action, obj("vault"))

    def test_it_cannot_copy(self, media):
        statements = media["identity_policies"]["rekey"]
        for resource in (obj("vault"), f"{LOGS_BUCKET}/rekey/copy.mov"):
            context = {"s3:x-amz-copy-source": "wf-vault/studio-a/master.mov"}
            assert "DenyCopies" in denied_by(statements, "s3:PutObject", resource, context)
        report = f"{LOGS_BUCKET}/rekey/report.csv"
        assert denied_by(statements, "s3:PutObject", report, {}) == []

    @pytest.mark.parametrize("bucket", ["intake", "vault", "review"])
    def test_bucket_policy_lets_it_read(self, media, bucket):
        statements = media["bucket_policies"][bucket]
        assert denied_by(statements, "s3:GetObjectVersion", obj(bucket), ctx(REKEY)) == []


FUNCTION_ARN = "arn:aws:lambda:us-east-1:222222222222:function:wildframe-test-key-emergency"

# What a stolen session would want: to copy or destroy files or keys, or to
# give itself or someone else the right to.
FORBIDDEN = [
    "s3:GetObject",
    "s3:GetObjectVersion",
    "s3:PutObject",
    "s3:DeleteObject",
    "s3:DeleteObjectVersion",
    "s3:BypassGovernanceRetention",
    "s3:PutBucketPolicy",
    "s3:PutLifecycleConfiguration",
    "s3:CreateJob",
    "kms:Decrypt",
    "kms:PutKeyPolicy",
    "kms:CreateGrant",
    "kms:CreateKey",
    "kms:ScheduleKeyDeletion",
    "iam:PassRole",
    "iam:PutRolePolicy",
    "sts:AssumeRole",
    "lambda:UpdateFunctionCode",
]


@pytest.mark.parametrize("action", FORBIDDEN)
def test_owner_role_is_explicitly_denied(media, action):
    # An explicit deny wins over a bucket or key policy that names the role.
    assert denied_by(media["identity_policies"]["owner"], action, "*", {})


def test_owner_role_calls_the_emergency_function_only(media):
    statements = media["identity_policies"]["owner"]
    assert granted(statements, "lambda:InvokeFunction", FUNCTION_ARN)
    assert denied_by(statements, "lambda:InvokeFunction", f"{FUNCTION_ARN}-other", {})
    assert [s["Action"] for s in statements if s["Effect"] == "Allow"] == [
        ["lambda:InvokeFunction"]
    ]


@pytest.mark.parametrize(
    "action",
    [
        "s3:GetObject",
        "s3:PutObject",
        "s3:DeleteObjectVersion",
        "s3:BypassGovernanceRetention",
        "kms:Decrypt",
        "kms:ScheduleKeyDeletion",
        "kms:CreateGrant",
    ],
)
def test_emergency_function_cannot_read_or_destroy(media, action):
    assert denied_by(media["identity_policies"]["function"], action, obj("vault"), {})


def policy_after_block(statements: list[dict], bucket: str) -> str:
    """The document block-bucket would send for this policy."""
    sent = []
    stored = json.dumps({"Version": "2012-10-17", "Statement": statements})

    class S3:
        def get_bucket_policy(self, Bucket):
            return {"Policy": sent[-1] if sent else stored}

        def put_bucket_policy(self, Bucket, Policy):
            sent.append(Policy)

    key_emergency.set_block(S3(), "production", "222222222222", bucket, True)
    return sent[0]


KEY_ARN = "arn:aws:kms:us-east-1:222222222222:key/new"
ALIAS_ARN = "arn:aws:kms:us-east-1:222222222222:alias/wildframe-test-studio/studio-a"


@pytest.mark.parametrize(
    ("action", "resource"),
    [
        ("kms:DescribeKey", KEY_ARN),
        ("kms:ListResourceTags", KEY_ARN),
        ("kms:GetKeyPolicy", KEY_ARN),
        ("kms:CreateKey", "*"),
        ("kms:TagResource", KEY_ARN),
        ("kms:EnableKeyRotation", KEY_ARN),
        ("kms:UpdateAlias", KEY_ARN),
        ("kms:UpdateAlias", ALIAS_ARN),
        ("kms:DisableKey", KEY_ARN),
        ("s3:GetBucketPolicy", BUCKETS["vault"]),
        ("s3:PutBucketPolicy", BUCKETS["vault"]),
        ("iam:PutRolePolicy", ROLES["encode"]),
    ],
)
def test_emergency_function_has_every_call_the_script_makes(media, action, resource):
    statements = media["identity_policies"]["function"]
    allowing = [
        s
        for s in statements
        if s["Effect"] == "Allow"
        and action in s["Action"]
        and any(fnmatchcase(resource, r) for r in s["Resource"])
    ]
    assert allowing and not denied_by(statements, action, resource, {})


def test_block_fits_at_the_largest_accepted_policy(tmp_path_factory):
    """Terraform keeps room for the block, however many studios there are."""
    ids = [f"{n:08d}-0000-4000-8000-000000000000" for n in range(40)]
    names = {n: f"wildframe-{n}-production-222222222222" for n in BUCKETS}
    planned = plan_media(
        tmp_path_factory.mktemp("many"),
        studio_ids=ids,
        studio_key_arns={i: f"arn:aws:kms:us-east-1:222222222222:key/{i}" for i in ids},
        bucket_arns={n: f"arn:aws:s3:::{name}" for n, name in names.items()},
        name_prefix="wildframe-production",
    )["bucket_policies"]["vault"]
    limit = 20480 - 1024  # media_vault.tf

    def size(statements):
        document = {"Version": "2012-10-17", "Statement": statements}
        return len(json.dumps(document, separators=(",", ":")))

    def with_studios(count):
        kept = set(ids[:count])
        out = []
        for statement in planned:
            if statement["Sid"].startswith("DenyForeignKey"):
                if statement["Resource"].split("/")[-2] not in kept:
                    continue
            if statement["Sid"] == "DenyUnknownPrefix":
                prefixes = [r for r in statement["NotResource"] if r.split("/")[-2] in kept]
                statement = statement | {"NotResource": prefixes}
            out.append(statement)
        return out

    accepted = max(n for n in range(1, 41) if size(with_studios(n)) <= limit)
    assert accepted < 40
    blocked = policy_after_block(with_studios(accepted), names["vault"])
    assert len(blocked) <= 20480

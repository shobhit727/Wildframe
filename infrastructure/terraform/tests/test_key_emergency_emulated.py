"""EMULATED: scripts/key_emergency.py against moto, not against AWS.

moto records the calls; it does not show how fast AWS applies them, or that the
owner role's permissions are enough.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import boto3
import moto
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import key_emergency  # noqa: E402

REGION = "us-east-1"
ARGS = ["--env", "test"]


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    with moto.mock_aws():
        kms = boto3.client("kms", region_name=REGION)
        s3 = boto3.client("s3", region_name=REGION)
        iam = boto3.client("iam", region_name=REGION)
        key = kms.create_key()["KeyMetadata"]["Arn"]
        kms.create_alias(AliasName="alias/wildframe-test-studio/a", TargetKeyId=key.split("/")[-1])
        s3.create_bucket(Bucket="wf-vault")
        rule = {
            "Sid": "Keys",
            "Effect": "Deny",
            "Principal": "*",
            "Action": "s3:PutObject",
            "Resource": "arn:aws:s3:::wf-vault/a/*",
            "Condition": {"StringNotEquals": {"x": key}},
        }
        s3.put_bucket_policy(
            Bucket="wf-vault",
            Policy=json.dumps({"Version": "2012-10-17", "Statement": [rule]}),
        )
        for name in key_emergency.ROLE_NAMES:
            iam.create_role(RoleName=f"wildframe-test-media-{name}", AssumeRolePolicyDocument="{}")
        yield kms, s3, iam, key


def statements(s3):
    return json.loads(s3.get_bucket_policy(Bucket="wf-vault")["Policy"])["Statement"]


def test_disable_key(world):
    kms, _, _, key = world
    key_emergency.main([*ARGS, "disable-key", "--studio", "a"])
    assert kms.describe_key(KeyId=key)["KeyMetadata"]["KeyState"] == "Disabled"


def test_revoke_sessions(world):
    _, _, iam, _ = world
    key_emergency.main([*ARGS, "revoke-sessions"])
    for name in key_emergency.ROLE_NAMES:
        policy = iam.get_role_policy(
            RoleName=f"wildframe-test-media-{name}", PolicyName="AWSRevokeOlderSessions"
        )["PolicyDocument"]
        assert "aws:TokenIssueTime" in json.dumps(policy)


def test_block_and_unblock(world):
    _, s3, _, _ = world
    key_emergency.main([*ARGS, "block-bucket", "--bucket", "wf-vault"])
    key_emergency.main([*ARGS, "block-bucket", "--bucket", "wf-vault"])
    assert [x["Sid"] for x in statements(s3)] == ["Keys", "EmergencyBlock"]
    key_emergency.main([*ARGS, "unblock-bucket", "--bucket", "wf-vault"])
    assert [x["Sid"] for x in statements(s3)] == ["Keys"]


def test_replace_key(world):
    kms, s3, _, old = world
    key_emergency.main([*ARGS, "replace-key", "--studio", "a", "--bucket", "wf-vault"])
    new = kms.describe_key(KeyId="alias/wildframe-test-studio/a")["KeyMetadata"]["Arn"]
    assert new != old
    assert statements(s3)[0]["Condition"]["StringNotEquals"]["x"] == new
    # The old key stays usable until someone disables it, by ARN: the alias has
    # already moved to the new key.
    assert kms.describe_key(KeyId=old)["KeyMetadata"]["KeyState"] == "Enabled"
    key_emergency.main([*ARGS, "disable-key", "--key", old])
    assert kms.describe_key(KeyId=old)["KeyMetadata"]["KeyState"] == "Disabled"
    assert kms.describe_key(KeyId=new)["KeyMetadata"]["KeyState"] == "Enabled"

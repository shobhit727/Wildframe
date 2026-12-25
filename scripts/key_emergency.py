#!/usr/bin/env python3
"""Cut off access to studio files and replace a studio key in an emergency.

Run it with the owner-emergency role (docs/runbooks/key-emergency.md). Nothing
here waits or asks for approval; CloudTrail records every call. No command
deletes a key.

    key_emergency.py --env production disable-key --studio ID | --key ARN
    key_emergency.py --env production revoke-sessions
    key_emergency.py --env production block-bucket --bucket NAME
    key_emergency.py --env production unblock-bucket --bucket NAME
    key_emergency.py --env production replace-key --studio ID --bucket NAME ...
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone

import boto3
from botocore.exceptions import ClientError

BLOCK_SID = "EmergencyBlock"
ROLE_NAMES = ("signer", "check", "encode", "preview", "promotion", "replication")


def alias_name(env: str, studio: str) -> str:
    return f"alias/wildframe-{env}-studio/{studio}"


def current_key(kms, env: str, studio: str) -> str:
    return kms.describe_key(KeyId=alias_name(env, studio))["KeyMetadata"]["Arn"]


def disable_key(kms, env: str, studio: str | None, key: str | None = None) -> str:
    """Disable the studio's current key, or the given key (the one replaced)."""
    arn = key or current_key(kms, env, studio)
    kms.disable_key(KeyId=arn.split("/")[-1])
    return arn


def revoke_sessions(iam, env: str) -> list[str]:
    """Deny everything to sessions issued before now, on every media role."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Deny",
                "Action": "*",
                "Resource": "*",
                "Condition": {"DateLessThan": {"aws:TokenIssueTime": now}},
            }
        ],
    }
    roles = [f"wildframe-{env}-media-{name}" for name in ROLE_NAMES]
    for role in roles:
        iam.put_role_policy(
            RoleName=role,
            PolicyName="AWSRevokeOlderSessions",
            PolicyDocument=json.dumps(policy),
        )
    return roles


def _policy(s3, bucket: str) -> dict:
    return json.loads(s3.get_bucket_policy(Bucket=bucket)["Policy"])


def set_block(s3, bucket: str, blocked: bool) -> None:
    """Add or remove a deny on every object request. Bucket settings stay open."""
    policy = _policy(s3, bucket)
    policy["Statement"] = [x for x in policy["Statement"] if x.get("Sid") != BLOCK_SID]
    if blocked:
        arn = f"arn:aws:s3:::{bucket}"
        policy["Statement"].append(
            {
                "Sid": BLOCK_SID,
                "Effect": "Deny",
                "Principal": "*",
                # Not the lock, hold or re-encryption actions: the step 3 batch
                # jobs run while the bucket is blocked.
                "Action": [
                    "s3:GetObject",
                    "s3:GetObjectVersion",
                    "s3:PutObject",
                    "s3:DeleteObject*",
                    "s3:ListMultipartUploadParts",
                    "s3:AbortMultipartUpload",
                ],
                "Resource": f"{arn}/*",
            }
        )
    s3.put_bucket_policy(Bucket=bucket, Policy=json.dumps(policy))


def replace_key(kms, s3, env: str, studio: str, buckets: list[str]) -> tuple[str, str]:
    """New key with the old key's policy; point the alias and bucket rules at it.

    Files already stored stay under the old key until they are re-encrypted.
    """
    old = current_key(kms, env, studio)
    policy = kms.get_key_policy(KeyId=old, PolicyName="default")["Policy"]
    new = kms.create_key(
        Description=f"Media files of studio {studio} (replacement)",
        Policy=policy,
        Tags=[{"TagKey": "Studio", "TagValue": studio}],
    )["KeyMetadata"]["Arn"]
    kms.enable_key_rotation(KeyId=new.split("/")[-1])
    for bucket in buckets:
        try:
            document = s3.get_bucket_policy(Bucket=bucket)["Policy"]
        except ClientError as error:
            raise SystemExit(f"{bucket}: cannot read the policy; new key is {new}") from error
        s3.put_bucket_policy(Bucket=bucket, Policy=document.replace(old, new))
    kms.update_alias(AliasName=alias_name(env, studio), TargetKeyId=new.split("/")[-1])
    return old, new


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env", required=True)
    parser.add_argument("--region", default="us-east-1")
    commands = parser.add_subparsers(dest="command", required=True)
    target = commands.add_parser("disable-key").add_mutually_exclusive_group(required=True)
    target.add_argument("--studio", help="the studio's current key")
    target.add_argument("--key", help="a key ARN, e.g. the old key after replace-key")
    commands.add_parser("revoke-sessions")
    for name in ("block-bucket", "unblock-bucket"):
        commands.add_parser(name).add_argument("--bucket", required=True)
    replace = commands.add_parser("replace-key")
    replace.add_argument("--studio", required=True)
    replace.add_argument("--bucket", action="append", required=True)
    args = parser.parse_args(argv)

    session = boto3.session.Session(region_name=args.region)
    if args.command == "disable-key":
        print("disabled", disable_key(session.client("kms"), args.env, args.studio, args.key))
    elif args.command == "revoke-sessions":
        print("revoked", *revoke_sessions(session.client("iam"), args.env))
    elif args.command == "replace-key":
        old, new = replace_key(
            session.client("kms"), session.client("s3"), args.env, args.studio, args.bucket
        )
        print(f"old key {old}\nnew key {new}")
    else:
        set_block(session.client("s3"), args.bucket, args.command == "block-bucket")
        print(args.command, args.bucket)


if __name__ == "__main__":
    main()

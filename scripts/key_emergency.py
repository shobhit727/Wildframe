#!/usr/bin/env python3
"""Cut off access to studio files and replace a studio key in an emergency.

The platform owner passes --invoke: the command then runs in the key-emergency
Lambda function, which holds the permissions; the owner's role can only call it
(docs/runbooks/key-emergency.md). Without --invoke the command runs with your own
credentials (account administrator). Nothing here waits or asks for approval.
No command deletes a key.

    key_emergency.py --env production --invoke disable-key --studio ID | --key ARN
    key_emergency.py --env production --invoke revoke-sessions
    key_emergency.py --env production --invoke block-bucket --bucket NAME
    key_emergency.py --env production --invoke replace-key --studio ID [--new-key ARN]
    key_emergency.py --env production --invoke status --studio ID            (read only)
    key_emergency.py --env production unblock-bucket --bucket NAME   (administrator)
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

BLOCK_SID = "EmergencyBlock"
ROLE_NAMES = ("signer", "check", "encode", "preview", "promotion", "replication")
BUCKET_KINDS = ("intake", "vault", "review")
SSE_KEY = "s3:x-amz-server-side-encryption-aws-kms-key-id"
FUNCTION_SUFFIX = "-key-emergency"
# Tag of a replacement key, naming the key it replaces.
REPLACES = "Replaces"
# What the Lambda function accepts. Lifting a block stays with an administrator.
FUNCTION_COMMANDS = ("disable-key", "revoke-sessions", "block-bucket", "replace-key", "status")


def alias_name(env: str, studio: str) -> str:
    return f"alias/wildframe-{env}-studio/{studio}"


def bucket_names(env: str, account: str) -> list[str]:
    return [f"wildframe-{kind}-{env}-{account}" for kind in BUCKET_KINDS]


def describe(kms, key: str) -> dict:
    return kms.describe_key(KeyId=key)["KeyMetadata"]


def current_key(kms, env: str, studio: str) -> str:
    return describe(kms, alias_name(env, studio))["Arn"]


def key_id(arn: str) -> str:
    return arn.split("/")[-1]


def disable_key(kms, env: str, studio: str | None, key: str | None = None) -> str:
    """Disable the studio's current key, or the given key (the one replaced)."""
    arn = key or current_key(kms, env, studio)
    kms.disable_key(KeyId=key_id(arn))
    return arn


def revoke_sessions(iam, env: str) -> list[str]:
    """Deny everything to sessions issued up to now, on every media role."""
    # 30 seconds ahead, as the IAM console does, to cover propagation.
    cutoff = datetime.now(timezone.utc) + timedelta(seconds=30)
    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Deny",
                "Action": "*",
                "Resource": "*",
                "Condition": {
                    "DateLessThan": {"aws:TokenIssueTime": cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")}
                },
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


def read_policy(s3, bucket: str) -> dict:
    return json.loads(s3.get_bucket_policy(Bucket=bucket)["Policy"])


def write_policy(s3, bucket: str, policy: dict) -> None:
    # No spaces: they count towards the 20 KB limit of a bucket policy.
    s3.put_bucket_policy(Bucket=bucket, Policy=json.dumps(policy, separators=(",", ":")))


def has_block(policy: dict) -> bool:
    return any(x.get("Sid") == BLOCK_SID for x in policy["Statement"])


def set_block(s3, env: str, account: str, bucket: str, blocked: bool, attempts: int = 5) -> None:
    """Add or remove one deny on every object request, and read it back.

    Bucket settings stay open. The statement is the same size whatever the number
    of studios; Terraform keeps room for it below the size limit.
    """
    policy = read_policy(s3, bucket)
    policy["Statement"] = [x for x in policy["Statement"] if x.get("Sid") != BLOCK_SID]
    if blocked:
        policy["Statement"].append(
            {
                "Sid": BLOCK_SID,
                "Effect": "Deny",
                "Principal": "*",
                # Not the lock, hold or re-encryption actions, and not the role
                # of the re-encryption batch job: it works on blocked buckets.
                "Action": [
                    "s3:GetObject",
                    "s3:GetObjectVersion",
                    "s3:PutObject",
                    "s3:DeleteObject*",
                    "s3:ListMultipartUploadParts",
                    "s3:AbortMultipartUpload",
                ],
                "Resource": f"arn:aws:s3:::{bucket}/*",
                "Condition": {
                    "ArnNotLike": {
                        "aws:PrincipalArn": f"arn:aws:iam::{account}:role/wildframe-{env}-media-rekey"
                    }
                },
            }
        )
    write_policy(s3, bucket, policy)
    for attempt in range(attempts):
        if has_block(read_policy(s3, bucket)) == blocked:
            return
        time.sleep(2**attempt)
    raise SystemExit(f"NOT finished. {bucket}: the change does not show yet. Run it again.")


def studio_rule(policy: dict, bucket: str, studio: str) -> dict:
    """The one statement that says which key the studio's uploads must name."""
    rules = [
        x
        for x in policy["Statement"]
        if x.get("Resource") == f"arn:aws:s3:::{bucket}/{studio}/*"
        and SSE_KEY in x.get("Condition", {}).get("StringNotEquals", {})
    ]
    if len(rules) != 1:
        raise SystemExit(f"{bucket}: expected one key rule for studio {studio}, found {len(rules)}")
    return rules[0]


def rule_key(policy: dict, bucket: str, studio: str) -> str:
    return studio_rule(policy, bucket, studio)["Condition"]["StringNotEquals"][SSE_KEY]


def bucket_key(s3, bucket: str, studio: str) -> str:
    return rule_key(read_policy(s3, bucket), bucket, studio)


def key_tags(kms, key: str) -> dict[str, str]:
    tags = kms.list_resource_tags(KeyId=key_id(key))["Tags"]
    return {tag["TagKey"]: tag["TagValue"] for tag in tags}


def replaced_by(kms, key: str) -> list[str]:
    """The keys this one replaced, newest first, as the Replaces tags record it.

    The tag is written when a key is created. It alone decides which of two keys
    is the newer one.
    """
    chain: list[str] = []
    while (previous := key_tags(kms, key).get(REPLACES)) and previous not in chain:
        chain.append(previous)
        key = previous
    return chain


def check_new_key(kms, studio: str, key: str) -> str:
    metadata = describe(kms, key)
    if key_tags(kms, metadata["KeyId"]).get("Studio") != studio:
        raise SystemExit(f"{key} is not a key of studio {studio}")
    if metadata["KeyState"] != "Enabled":
        raise SystemExit(f"{key} is {metadata['KeyState']}, not Enabled")
    return metadata["Arn"]


def unexpected_principals(policy: str, env: str, account: str) -> list[str]:
    """Principals a key policy allows that Terraform does not put there."""
    roles = [*(f"media-{name}" for name in ROLE_NAMES), "media-rekey", "key-emergency-function"]
    expected = {f"arn:aws:iam::{account}:role/wildframe-{env}-{role}" for role in roles}
    expected.add(f"arn:aws:iam::{account}:root")
    found = set()
    for statement in json.loads(policy)["Statement"]:
        if statement["Effect"] != "Allow":
            continue
        principal = statement.get("Principal", statement.get("NotPrincipal", "*"))
        values = principal.values() if isinstance(principal, dict) else [principal]
        for value in values:
            found.update(value if isinstance(value, list) else [value])
    return sorted(found - expected)


def create_replacement(kms, env: str, account: str, studio: str, old: str) -> str:
    policy = kms.get_key_policy(KeyId=key_id(old), PolicyName="default")["Policy"]
    for principal in unexpected_principals(policy, env, account):
        print(
            f"WARNING: the key policy also allows {principal}; the new key copies it. "
            "Apply the policy difference that terraform plan shows."
        )
    new = kms.create_key(
        Description=f"Media files of studio {studio} (replacement)",
        Policy=policy,
        Tags=[{"TagKey": "Studio", "TagValue": studio}, {"TagKey": REPLACES, "TagValue": old}],
    )["KeyMetadata"]["Arn"]
    print(f"new key {new}", flush=True)
    # In the function, also straight to its log: a timeout loses the reply.
    print(f"created {new} to replace {old}", file=sys.__stderr__, flush=True)
    return new


def differences(
    kms, s3, env: str, studio: str, buckets: list[str], new: str, blocked: set[str]
) -> list[str]:
    left = []
    for bucket in buckets:
        try:
            policy = read_policy(s3, bucket)
        except ClientError as error:
            left.append(f"{bucket}: cannot read the policy ({error.response['Error']['Code']})")
            continue
        found = rule_key(policy, bucket, studio)
        if found != new:
            left.append(f"{bucket}: still names {found}")
        if bucket in blocked and not has_block(policy):
            left.append(f"{bucket}: the block is gone, run block-bucket again")
    try:
        found = current_key(kms, env, studio)
    except ClientError as error:
        left.append(f"alias: cannot read ({error.response['Error']['Code']})")
    else:
        if found != new:
            left.append(f"{alias_name(env, studio)}: still points at {found}")
    return left


def choose_key(
    kms, env: str, account: str, studio: str, present: set[str], new_key: str | None
) -> str:
    """The key that the alias and the three buckets must name.

    Never a key that one of the present keys has replaced.
    """
    if new_key:
        new = check_new_key(kms, studio, new_key)
        for key in sorted(present):
            if new in replaced_by(kms, key):
                raise SystemExit(
                    f"{new} has been replaced by {key}. This tool never goes back to a "
                    "replaced key. Nothing changed."
                )
        return new
    if len(present) == 1:
        return create_replacement(kms, env, account, studio, next(iter(present)))
    for key in sorted(present):
        if present - {key} <= set(replaced_by(kms, key)):
            print(f"finishing with {key}")
            return check_new_key(kms, studio, key)
    raise SystemExit(
        f"the alias and the buckets name {', '.join(sorted(present))}, and the key tags do not "
        "say which replaced the others. Nothing changed. Run again with --new-key ARN."
    )


def replace_key(
    kms,
    s3,
    env: str,
    account: str,
    studio: str,
    new_key: str | None = None,
    attempts: int = 5,
) -> tuple[list[str], str]:
    """Bring the three bucket rules and the alias of a studio to one new key.

    If the alias and the buckets all name one key, a new key is created with its
    policy. If they differ, an earlier run is finished: see choose_key. Returns
    the replaced keys and the new one. Files already stored stay under the old
    key until they are re-encrypted.
    """
    buckets = bucket_names(env, account)
    aliased = current_key(kms, env, studio)
    # Reads all three before anything changes.
    policies = {bucket: read_policy(s3, bucket) for bucket in buckets}
    named = [rule_key(policies[bucket], bucket, studio) for bucket in buckets]
    blocked = {bucket for bucket in buckets if has_block(policies[bucket])}
    present = {aliased, *named}
    new = choose_key(kms, env, account, studio, present, new_key)
    old = replaced_by(kms, new)
    old += sorted(present - {new, *old})

    failed = []
    try:
        kms.enable_key_rotation(KeyId=key_id(new))
    except ClientError as error:
        failed.append(f"rotation of the new key: {error.response['Error']['Code']}")
    for bucket in buckets:
        try:
            policy = read_policy(s3, bucket)
            condition = studio_rule(policy, bucket, studio)["Condition"]["StringNotEquals"]
            found = condition[SSE_KEY]
            if found == new:
                continue
            if new in replaced_by(kms, found):
                failed.append(f"{bucket}: names the newer key {found}")
                continue
            condition[SSE_KEY] = new
            write_policy(s3, bucket, policy)
        except ClientError as error:
            failed.append(f"{bucket}: {error.response['Error']['Code']}")
    if not failed:
        # Last, so that a run that stopped earlier still shows which key is old.
        try:
            kms.update_alias(AliasName=alias_name(env, studio), TargetKeyId=key_id(new))
        except ClientError as error:
            failed.append(f"alias: {error.response['Error']['Code']}")

    for attempt in range(attempts):
        left = differences(kms, s3, env, studio, buckets, new, blocked)
        if not left:
            break
        if attempt + 1 < attempts:
            time.sleep(2**attempt)  # AWS is eventually consistent
    if left or failed:
        raise SystemExit(
            "NOT finished. "
            + "; ".join([*failed, *left])
            + f". Run again: replace-key --studio {studio} --new-key {new}"
        )
    return old, new


def status(kms, s3, env: str, account: str, studio: str) -> None:
    """Print what is in place now. Changes nothing."""

    def shown(key: str) -> str:
        return f"{key} ({describe(kms, key)['KeyState']})"

    aliased = current_key(kms, env, studio)
    keys = {aliased}
    print(f"alias {alias_name(env, studio)}: {shown(aliased)}")
    for bucket in bucket_names(env, account):
        policy = read_policy(s3, bucket)
        key = rule_key(policy, bucket, studio)
        keys.add(key)
        print(f"{bucket}: {'BLOCKED' if has_block(policy) else 'not blocked'}, key {shown(key)}")
    print("all name one key" if len(keys) == 1 else "KEYS DIFFER: run replace-key")


def parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env", required=True)
    parser.add_argument("--region", default="us-east-1")
    parser.add_argument("--invoke", action="store_true", help="run in the key-emergency function")
    commands = parser.add_subparsers(dest="command", required=True)
    target = commands.add_parser("disable-key").add_mutually_exclusive_group(required=True)
    target.add_argument("--studio", help="the studio's current key")
    target.add_argument("--key", help="a key ARN, e.g. the old key after replace-key")
    commands.add_parser("revoke-sessions")
    for name in ("block-bucket", "unblock-bucket"):
        commands.add_parser(name).add_argument("--bucket", required=True)
    replace = commands.add_parser("replace-key")
    replace.add_argument("--studio", required=True)
    replace.add_argument("--new-key", help="finish with this key instead of creating one")
    commands.add_parser("status").add_argument("--studio", required=True)
    args = parser.parse_args(argv)
    studio = getattr(args, "studio", None)
    if studio is not None and not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", studio):
        parser.error("not a studio id")
    return args


def run(args: argparse.Namespace, session, account: str) -> None:
    if args.command == "disable-key":
        print("disabled", disable_key(session.client("kms"), args.env, args.studio, args.key))
    elif args.command == "revoke-sessions":
        print("revoked", *revoke_sessions(session.client("iam"), args.env))
    elif args.command == "replace-key":
        old, new = replace_key(
            session.client("kms"),
            session.client("s3"),
            args.env,
            account,
            args.studio,
            args.new_key,
        )
        print(f"old keys {' '.join(old)}\nnew key {new}\nbuckets and alias name the new key")
    elif args.command == "status":
        status(session.client("kms"), session.client("s3"), args.env, account, args.studio)
    else:
        blocked = args.command == "block-bucket"
        set_block(session.client("s3"), args.env, account, args.bucket, blocked)
        print(args.command, args.bucket)


def lambda_handler(event: dict, context) -> dict:
    """Entry point of the key-emergency function: {"argv": [command, options]}.

    The environment comes from the function's own name, never from the caller.
    """
    env = context.function_name.removeprefix("wildframe-").removesuffix(FUNCTION_SUFFIX)
    account = context.invoked_function_arn.split(":")[4]
    output = io.StringIO()
    error = None
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
        try:
            command = [str(x) for x in event["argv"]]
            if not command or command[0] not in FUNCTION_COMMANDS:
                raise SystemExit(f"allowed commands: {', '.join(FUNCTION_COMMANDS)}")
            session = boto3.session.Session()
            args = parse(["--env", env, *command])
            if args.env != env or args.command != command[0]:
                raise SystemExit("only the command and its options may be sent")
            run(args, session, account)
        except SystemExit as stop:
            error = str(stop)
        except (BotoCoreError, ClientError, KeyError) as failure:
            error = f"{type(failure).__name__}: {failure}"
    print(json.dumps({"argv": event.get("argv"), "output": output.getvalue(), "error": error}))
    return {"ok": error is None, "output": output.getvalue(), "error": error}


def invoke(args: argparse.Namespace, argv: list[str], session) -> None:
    command = argv[argv.index(args.command) :]
    # No retries: a repeated call would run the command twice.
    config = Config(read_timeout=130, retries={"total_max_attempts": 1})
    response = session.client("lambda", config=config).invoke(
        FunctionName=f"wildframe-{args.env}{FUNCTION_SUFFIX}",
        Payload=json.dumps({"argv": command}).encode(),
    )
    result = json.loads(response["Payload"].read())
    print(result.get("output", ""), end="")
    if response.get("FunctionError") or not result.get("ok"):
        raise SystemExit(result.get("error") or result.get("errorMessage") or "the function failed")


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    args = parse(argv)
    session = boto3.session.Session(region_name=args.region)
    if args.invoke:
        invoke(args, argv, session)
    else:
        run(args, session, session.client("sts").get_caller_identity()["Account"])


if __name__ == "__main__":
    main()

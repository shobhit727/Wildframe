"""EMULATED: scripts/key_emergency.py against moto, not against AWS.

moto records the calls; it does not show how fast AWS applies them, or that the
function's permissions are enough. The bucket policies are the planned ones.
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import boto3
import moto
import pytest
from botocore.exceptions import ClientError
from conftest import BUCKETS, KEYS

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import key_emergency  # noqa: E402

REGION = "us-east-1"
ACCOUNT = "123456789012"
KINDS = ("intake", "vault", "review")
NAMES = {kind: f"wildframe-{kind}-test-{ACCOUNT}" for kind in KINDS}
SSE_KEY = key_emergency.SSE_KEY
CONTEXT = SimpleNamespace(
    function_name="wildframe-test-key-emergency",
    invoked_function_arn=f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:wildframe-test-key-emergency",
)


@pytest.fixture
def world(monkeypatch, media):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setattr(key_emergency.time, "sleep", lambda seconds: None)
    with moto.mock_aws():
        clients = {n: boto3.client(n, region_name=REGION) for n in ("kms", "s3", "iam")}
        kms, s3, iam = clients["kms"], clients["s3"], clients["iam"]
        keys = {}
        for studio in ("studio-a", "studio-b"):
            keys[studio] = kms.create_key(Tags=[{"TagKey": "Studio", "TagValue": studio}])[
                "KeyMetadata"
            ]["Arn"]
            kms.create_alias(
                AliasName=f"alias/wildframe-test-studio/{studio}",
                TargetKeyId=keys[studio].split("/")[-1],
            )
        for kind, name in NAMES.items():
            s3.create_bucket(Bucket=name)
            text = json.dumps(
                {"Version": "2012-10-17", "Statement": media["bucket_policies"][kind]}
            )
            text = text.replace(BUCKETS[kind], f"arn:aws:s3:::{name}")
            for studio, arn in keys.items():
                text = text.replace(f'"{KEYS[studio]}"', f'"{arn}"')
            s3.put_bucket_policy(Bucket=name, Policy=text)
        for name in key_emergency.ROLE_NAMES:
            iam.create_role(RoleName=f"wildframe-test-media-{name}", AssumeRolePolicyDocument="{}")
        yield SimpleNamespace(kms=kms, s3=s3, iam=iam, keys=keys, old=keys["studio-a"])


def statements(world, kind):
    return json.loads(world.s3.get_bucket_policy(Bucket=NAMES[kind])["Policy"])["Statement"]


def named(world, kind, studio="studio-a"):
    return key_emergency.bucket_key(world.s3, NAMES[kind], studio)


def aliased(world):
    return key_emergency.current_key(world.kms, "test", "studio-a")


def key_count(world):
    return len(world.kms.list_keys()["Keys"])


def call(*argv):
    return key_emergency.lambda_handler({"argv": list(argv)}, CONTEXT)


def replace(world, kms=None, s3=None, new_key=None):
    return key_emergency.replace_key(
        kms or world.kms, s3 or world.s3, "test", ACCOUNT, "studio-a", new_key
    )


class Failing:
    """A client whose given method fails on one call, or does nothing."""

    def __init__(self, client, method, call=1, silent=False, onwards=False):
        self.client, self.method, self.call, self.silent = client, method, call, silent
        self.onwards = onwards
        self.calls = 0

    def __getattr__(self, name):
        real = getattr(self.client, name)
        if name != self.method:
            return real

        def wrapped(*args, **kwargs):
            self.calls += 1
            if self.calls < self.call or (self.calls > self.call and not self.onwards):
                return real(*args, **kwargs)
            if self.silent:
                return {}
            raise ClientError({"Error": {"Code": "InternalError", "Message": "boom"}}, name)

        return wrapped


def assert_converged(world, new):
    assert new != world.old
    assert [named(world, kind) for kind in KINDS] == [new] * 3
    assert aliased(world) == new
    assert [named(world, kind, "studio-b") for kind in KINDS] == [world.keys["studio-b"]] * 3
    assert world.kms.get_key_rotation_status(KeyId=new.split("/")[-1])["KeyRotationEnabled"]


def test_replace_key(world):
    result = call("replace-key", "--studio", "studio-a")
    assert result["ok"], result
    assert f"old keys {world.old}" in result["output"]
    assert "WARNING" not in result["output"]
    assert_converged(world, aliased(world))
    assert key_count(world) == 3


STEPS = [
    *[("s3", "get_bucket_policy", n) for n in range(1, 7)],
    ("kms", "get_key_policy", 1),
    ("kms", "create_key", 1),
    ("kms", "enable_key_rotation", 1),
    *[("s3", "put_bucket_policy", n) for n in range(1, 4)],
    ("kms", "update_alias", 1),
]


@pytest.mark.parametrize(("service", "method", "nth"), STEPS)
def test_a_run_after_a_failure_at_any_step_finishes_with_one_key(world, service, method, nth):
    failing = Failing(getattr(world, service), method, nth)
    with pytest.raises((SystemExit, ClientError)):
        replace(world, **{service: failing})
    old, new = replace(world)
    assert old == [world.old]
    assert_converged(world, new)
    assert key_count(world) == 3  # no second new key


class Stale:
    """An S3 client that answers one read of one bucket with an old policy."""

    def __init__(self, client, document, call):
        self.client, self.document, self.call, self.calls = client, document, call, 0

    def __getattr__(self, name):
        real = getattr(self.client, name)
        if name != "get_bucket_policy":
            return real

        def wrapped(**kwargs):
            self.calls += 1
            return (
                {"Policy": self.document[kwargs["Bucket"]]}
                if self.calls == self.call
                else real(**kwargs)
            )

        return wrapped


def documents(world):
    return {name: world.s3.get_bucket_policy(Bucket=name)["Policy"] for name in NAMES.values()}


def assert_old_key_gone(world, new):
    """The replaced key is named nowhere, and the newer one everywhere."""
    assert [named(world, kind) for kind in KINDS] == [new] * 3
    assert aliased(world) == new


@pytest.mark.parametrize(
    ("service", "method", "nth"),
    [*[("s3", "put_bucket_policy", n) for n in (1, 2, 3)], ("kms", "update_alias", 1)],
)
def test_second_run_after_a_write_that_did_not_happen(world, service, method, nth):
    failing = Failing(getattr(world, service), method, nth, silent=True)
    with pytest.raises(SystemExit, match="NOT finished"):
        replace(world, **{service: failing})
    old, new = replace(world)
    assert old == [world.old]
    assert_converged(world, new)
    assert key_count(world) == 3


@pytest.mark.parametrize("nth", range(1, 10))
def test_second_run_with_an_outdated_read(world, nth):
    before = documents(world)
    _, first = replace(world)
    try:
        _, new = replace(world, s3=Stale(world.s3, before, nth))
    except SystemExit as stop:
        assert "NOT finished" in str(stop)
        return
    assert new != world.old
    assert_old_key_gone(world, new)
    assert new == first or first in key_emergency.replaced_by(world.kms, new)


def test_second_run_after_a_finished_run_goes_forward(world):
    _, first = replace(world)
    old, second = replace(world)
    assert old == [first, world.old]  # the key replaced first is still named
    assert_old_key_gone(world, second)


def test_second_run_after_two_studios_at_once(world):
    before = documents(world)
    _, first = replace(world)
    # The other studio's run wrote intake from a policy read before this one.
    key_emergency.replace_key(
        world.kms, Stale(world.s3, before, 4), "test", ACCOUNT, "studio-b", None
    )
    assert named(world, "intake") == world.old
    old, new = replace(world)
    assert new == first and old == [world.old]
    assert_old_key_gone(world, first)
    assert key_count(world) == 4


def test_a_replaced_key_is_refused_as_new_key(world):
    _, new = replace(world)
    with pytest.raises(SystemExit, match="never goes back"):
        replace(world, new_key=world.old)
    assert_old_key_gone(world, new)


def test_keys_without_tags_to_order_them_change_nothing(world):
    other = world.kms.create_key(Tags=[{"TagKey": "Studio", "TagValue": "studio-a"}])
    world.kms.update_alias(
        AliasName="alias/wildframe-test-studio/studio-a",
        TargetKeyId=other["KeyMetadata"]["KeyId"],
    )
    with pytest.raises(SystemExit, match="Nothing changed"):
        replace(world)
    assert [named(world, kind) for kind in KINDS] == [world.old] * 3
    assert key_count(world) == 3


def test_a_lost_block_is_reported(world):
    before = documents(world)
    assert call("block-bucket", "--bucket", NAMES["intake"])["ok"]
    with pytest.raises(SystemExit, match="the block is gone"):
        replace(world, s3=Stale(world.s3, before, 4))


def test_block_that_does_not_show_is_reported(world):
    with pytest.raises(SystemExit, match="NOT finished"):
        key_emergency.set_block(
            Failing(world.s3, "put_bucket_policy", silent=True),
            "test",
            ACCOUNT,
            NAMES["vault"],
            True,
        )


def test_status_reads_only(world):
    call("block-bucket", "--bucket", NAMES["vault"])
    before = documents(world)
    result = call("status", "--studio", "studio-a")
    assert result["ok"] and "all name one key" in result["output"], result
    assert f"{NAMES['vault']}: BLOCKED" in result["output"]
    assert documents(world) == before and key_count(world) == 2


def test_an_unexpected_principal_is_warned_about(world):
    stranger = "arn:aws:iam::999999999999:root"
    statement = {
        "Effect": "Allow",
        "Principal": {"AWS": stranger},
        "Action": "kms:*",
        "Resource": "*",
    }
    world.kms.put_key_policy(
        KeyId=world.old.split("/")[-1],
        PolicyName="default",
        Policy=json.dumps({"Version": "2012-10-17", "Statement": [statement]}),
    )
    result = call("replace-key", "--studio", "studio-a")
    assert result["ok"] and f"WARNING: the key policy also allows {stranger}" in result["output"]


def test_failure_names_what_is_left(world):
    with pytest.raises(SystemExit) as stop:
        replace(world, s3=Failing(world.s3, "put_bucket_policy", 2))
    message = str(stop.value)
    assert f"{NAMES['vault']}: still names {world.old}" in message
    assert "alias/wildframe-test-studio/studio-a: still points at" in message
    assert f"--new-key {named(world, 'intake')}" in message


def test_the_end_check_catches_a_write_that_did_not_happen(world):
    with pytest.raises(SystemExit, match="NOT finished"):
        replace(world, s3=Failing(world.s3, "put_bucket_policy", 3, silent=True))


def test_several_new_keys_need_a_choice(world):
    for nth_bucket in ("intake", "vault"):
        key = world.kms.create_key(Tags=[{"TagKey": "Studio", "TagValue": "studio-a"}])
        policy = json.dumps({"Version": "2012-10-17", "Statement": statements(world, nth_bucket)})
        arn = key["KeyMetadata"]["Arn"]
        world.s3.put_bucket_policy(Bucket=NAMES[nth_bucket], Policy=policy.replace(world.old, arn))
    with pytest.raises(SystemExit, match="--new-key"):
        replace(world)
    chosen = named(world, "vault")
    _, new = replace(world, new_key=chosen)
    assert new == chosen
    assert_converged(world, new)


def test_new_key_must_belong_to_the_studio_and_be_enabled(world):
    with pytest.raises(SystemExit, match="not a key of studio"):
        replace(world, new_key=world.keys["studio-b"])
    world.kms.disable_key(KeyId=world.old.split("/")[-1])
    with pytest.raises(SystemExit, match="not Enabled"):
        replace(world, new_key=world.old)


def test_a_bucket_without_the_studio_rule_stops_before_any_change(world):
    kept = [s for s in statements(world, "review") if "studio-a" not in str(s.get("Resource"))]
    world.s3.put_bucket_policy(
        Bucket=NAMES["review"],
        Policy=json.dumps({"Version": "2012-10-17", "Statement": kept}),
    )
    with pytest.raises(SystemExit, match="expected one key rule"):
        replace(world)
    assert named(world, "intake") == world.old
    assert key_count(world) == 2


def test_disable_key(world):
    assert call("disable-key", "--studio", "studio-a")["ok"]
    state = world.kms.describe_key(KeyId=world.old)["KeyMetadata"]["KeyState"]
    assert state == "Disabled"


def test_revoke_sessions(world):
    assert call("revoke-sessions")["ok"]
    for name in key_emergency.ROLE_NAMES:
        document = world.iam.get_role_policy(
            RoleName=f"wildframe-test-media-{name}", PolicyName="AWSRevokeOlderSessions"
        )["PolicyDocument"]
        assert document["Statement"][0]["Effect"] == "Deny"


def test_block_and_unblock(world):
    before = statements(world, "vault")
    assert call("block-bucket", "--bucket", NAMES["vault"])["ok"]
    (block,) = [s for s in statements(world, "vault") if s["Sid"] == "EmergencyBlock"]
    assert block["Condition"]["ArnNotLike"]["aws:PrincipalArn"].endswith("-media-rekey")
    key_emergency.main(["--env", "test", "unblock-bucket", "--bucket", NAMES["vault"]])
    assert statements(world, "vault") == before


@pytest.mark.parametrize(
    "argv",
    [
        ["unblock-bucket", "--bucket", "x"],
        ["--env", "production", "revoke-sessions"],
        ["replace-key", "--studio", "../x"],
        ["delete-key"],
        [],
    ],
)
def test_function_refuses_other_commands(world, argv):
    assert not call(*argv)["ok"]
    assert key_count(world) == 2


def test_function_reports_a_failure(world):
    result = call("block-bucket", "--bucket", "no-such-bucket")
    assert not result["ok"] and "NoSuchBucket" in result["error"]


def test_invoke_sends_the_command_and_fails_loudly(monkeypatch, capsys):
    sent = []

    class Lambda:
        def invoke(self, FunctionName, Payload):
            sent.append((FunctionName, json.loads(Payload)))
            body = {"ok": False, "output": "new key k\n", "error": "NOT finished"}
            return {"Payload": io.BytesIO(json.dumps(body).encode())}

    session = SimpleNamespace(client=lambda name, config=None: Lambda())
    monkeypatch.setattr(key_emergency.boto3.session, "Session", lambda **kwargs: session)
    with pytest.raises(SystemExit, match="NOT finished"):
        key_emergency.main(["--env", "test", "--invoke", "replace-key", "--studio", "studio-a"])
    assert sent == [
        ("wildframe-test-key-emergency", {"argv": ["replace-key", "--studio", "studio-a"]})
    ]
    assert "new key k" in capsys.readouterr().out

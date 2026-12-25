"""Plan the provider-free policy modules and hand their JSON to the tests.

Needs the terraform binary; uses no provider, no credentials and no network.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

MODULES = Path(__file__).resolve().parents[1] / "modules"
MEDIA = "222222222222"
BACKUP = "333333333333"
STUDIOS = ["studio-a", "studio-b"]
KEYS = {s: f"arn:aws:kms:us-east-1:{MEDIA}:key/{s}" for s in STUDIOS}
ROLES = {
    n: f"arn:aws:iam::{MEDIA}:role/{n}"
    for n in ("signer", "check", "encode", "preview", "promotion", "replication")
}
OWNER = f"arn:aws:iam::{MEDIA}:role/owner"
REKEY = f"arn:aws:iam::{MEDIA}:role/rekey"
STOPPER = f"arn:aws:iam::{MEDIA}:role/key-emergency-function"
LOCK_ADMIN = f"arn:aws:iam::{MEDIA}:role/lock-admin"
LOGS_BUCKET = "arn:aws:s3:::wf-logs"
ENDPOINT = "vpce-0123456789"
BUCKETS = {n: f"arn:aws:s3:::wf-{n}" for n in ("intake", "vault", "review", "replica")}
OUTPUT_BUCKET = "arn:aws:s3:::wf-videos"
OUTPUT_KEY = "arn:aws:kms:us-east-1:111111111111:key/output"


def plan_outputs(module: str, variables: dict, tmp: Path) -> dict:
    terraform = shutil.which("terraform")
    assert terraform, "terraform must be on PATH"
    shutil.copytree(MODULES / module, tmp, dirs_exist_ok=True)
    (tmp / "t.tfvars.json").write_text(json.dumps(variables))

    def run(*args: str) -> str:
        return subprocess.run(
            [terraform, *args], cwd=tmp, check=True, capture_output=True, text=True
        ).stdout

    run("init", "-input=false")
    run("plan", "-input=false", "-var-file=t.tfvars.json", "-out=plan.bin")
    planned = json.loads(run("show", "-json", "plan.bin"))["planned_values"]["outputs"]
    return {name: output["value"] for name, output in planned.items()}


def media_variables(**overrides) -> dict:
    return {
        "region": "us-east-1",
        "dr_region": "us-west-2",
        "media_account_id": MEDIA,
        "backup_account_id": BACKUP,
        "bucket_arns": BUCKETS,
        "studio_ids": STUDIOS,
        "studio_key_arns": KEYS,
        "role_arns": ROLES,
        "rekey_role_arns": [REKEY],
        "key_stop_role_arns": [STOPPER],
        "lock_admin_arns": [LOCK_ADMIN],
        "list_admin_arns": [LOCK_ADMIN],
        "vpc_endpoint_id": ENDPOINT,
        "name_prefix": "wildframe-test",
        "logs_bucket_arn": LOGS_BUCKET,
    } | overrides


def plan_media(tmp: Path, **overrides) -> dict:
    out = plan_outputs("media_policies", media_variables(**overrides), tmp)
    return {
        kind: {name: json.loads(doc)["Statement"] for name, doc in docs.items()}
        for kind, docs in out.items()
    }


@pytest.fixture(scope="session")
def media(tmp_path_factory):
    return plan_media(tmp_path_factory.mktemp("media"))


@pytest.fixture(scope="session")
def output_statements(tmp_path_factory):
    out = plan_outputs(
        "output_policy",
        {"bucket_arn": OUTPUT_BUCKET, "key_arn": OUTPUT_KEY},
        tmp_path_factory.mktemp("output"),
    )
    return json.loads(out["statements"])

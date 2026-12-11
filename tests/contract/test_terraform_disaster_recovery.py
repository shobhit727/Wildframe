"""Terraform encodes the disaster-recovery contract (#1281).

Owner targets: RPO 15 min, RTO 4 h, cross-region. This parses the HCL (no AWS,
no provider download) and pins the settings that make those targets true, so a
refactor cannot silently drop them:

* Aurora keeps automated backups (PITR) for >= 7 days, never deletes them with
  the cluster, and is deletion-protected outside development;
* an AWS Backup plan copies recovery points to a vault in the DR region;
* the media bucket is versioned and replicated cross-region with Replication
  Time Control (15 min), a DR-region KMS key, and delete markers NOT
  replicated (removed content stays in S3).
"""

from __future__ import annotations

from pathlib import Path

import pytest

import hcl2  # python-hcl2: installed by the CI job; a missing install must fail, not skip

TF_DIR = Path(__file__).resolve().parents[2] / "infrastructure" / "terraform"


def _unq(value):
    if isinstance(value, str) and len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1]
    return value


def _load() -> dict[tuple[str, str], dict]:
    out: dict[tuple[str, str], dict] = {}
    for path in sorted(TF_DIR.glob("*.tf")):
        with path.open() as fh:
            doc = hcl2.load(fh)
        for block in doc.get("resource", []):
            for rtype, named in block.items():
                for name, body in named.items():
                    out[(_unq(rtype), _unq(name))] = body
    return out


def _variables() -> dict[str, dict]:
    out = {}
    for path in sorted(TF_DIR.glob("*.tf")):
        with path.open() as fh:
            doc = hcl2.load(fh)
        for block in doc.get("variable", []):
            for name, body in block.items():
                out[_unq(name)] = body
    return out


RES = _load()


def _one(rtype: str, name: str) -> dict:
    assert (rtype, name) in RES, f"{rtype}.{name} is missing from infrastructure/terraform"
    return RES[(rtype, name)]


def _sub(body: dict, key: str) -> dict:
    blocks = body.get(key)
    assert blocks, f"block `{key}` missing"
    return blocks[0]


def test_aurora_has_pitr_retention_and_keeps_backups():
    c = _one("aws_rds_cluster", "postgres")
    assert "var.db_backup_retention" in str(c["backup_retention_period"])
    default = _variables()["db_backup_retention"]["default"]
    assert default >= 7
    # Without this, deleting the cluster deletes the PITR window with it.
    assert c["delete_automated_backups"] is False


def test_aurora_is_deletion_protected_outside_development():
    c = _one("aws_rds_cluster", "postgres")
    expr = str(c["deletion_protection"])
    assert "development" in expr and "!=" in expr, expr
    assert c["storage_encrypted"] is True


def test_aws_backup_plan_copies_aurora_to_dr_region():
    plan = _one("aws_backup_plan", "aurora")
    rule = _sub(plan, "rule")
    copy = _sub(rule, "copy_action")
    assert "aws_backup_vault.dr" in str(copy["destination_vault_arn"])
    assert "aws_backup_vault.primary" in str(rule["target_vault_name"])
    assert _sub(copy, "lifecycle")["delete_after"]
    vault = _one("aws_backup_vault", "dr")
    assert vault["provider"] == "${aws.dr}"
    assert "aws_kms_key.dr_backup" in str(vault["kms_key_arn"])
    sel = _one("aws_backup_selection", "aurora")
    assert "aws_rds_cluster.postgres.arn" in str(sel["resources"])


def test_backup_schedule_is_at_least_hourly():
    default = _unq(_variables()["dr_backup_schedule"]["default"])
    assert default.startswith("cron(0 * * * ? *)"), default


def test_dr_region_is_a_variable_and_differs_from_primary():
    v = _variables()
    assert _unq(v["dr_region"]["default"]) != _unq(v["aws_region"]["default"])
    assert v["dr_enabled"]["default"] is True


def test_media_bucket_is_versioned_and_replicated_with_rtc():
    ver = _sub(_one("aws_s3_bucket_versioning", "videos"), "versioning_configuration")
    assert _unq(ver["status"]) == "Enabled"
    dr_ver = _sub(_one("aws_s3_bucket_versioning", "videos_dr"), "versioning_configuration")
    assert _unq(dr_ver["status"]) == "Enabled"

    rep = _one("aws_s3_bucket_replication_configuration", "videos")
    assert "aws_s3_bucket.videos.id" in str(rep["bucket"])
    rule = _sub(rep, "rule")
    assert _unq(rule["status"]) == "Enabled"
    dest = _sub(rule, "destination")
    assert "aws_s3_bucket.videos_dr" in str(dest["bucket"])
    assert "aws_kms_key.dr_s3" in str(_sub(dest, "encryption_configuration")["replica_kms_key_id"])
    rtc = _sub(dest, "replication_time")
    assert _unq(rtc["status"]) == "Enabled"
    assert _sub(rtc, "time")["minutes"] == 15  # the RPO


def test_removed_content_is_not_deleted_from_the_replica():
    rule = _sub(_one("aws_s3_bucket_replication_configuration", "videos"), "rule")
    assert _unq(_sub(rule, "delete_marker_replication")["status"]) == "Disabled"


def test_dr_bucket_is_private_and_kms_encrypted_in_the_dr_region():
    bucket = _one("aws_s3_bucket", "videos_dr")
    assert bucket["provider"] == "${aws.dr}"
    pab = _one("aws_s3_bucket_public_access_block", "videos_dr")
    assert all(pab[k] is True for k in (
        "block_public_acls", "block_public_policy",
        "ignore_public_acls", "restrict_public_buckets",
    ))
    sse = _sub(_sub(_one("aws_s3_bucket_server_side_encryption_configuration", "videos_dr"), "rule"),
               "apply_server_side_encryption_by_default")
    assert _unq(sse["sse_algorithm"]) == "aws:kms"
    key = _one("aws_kms_key", "dr_s3")
    assert key["provider"] == "${aws.dr}" and key["enable_key_rotation"] is True

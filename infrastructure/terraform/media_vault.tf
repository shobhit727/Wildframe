# Media storage (docs/adr/0028):
#   intake  browser uploads through presigned part links, emptied after 7 days
#   vault   masters: Object Lock, versioned, VPC endpoint only, replicated
#   review  encodes awaiting release, VPC endpoint only
# Released output stays in aws_s3_bucket.videos (main.tf), which CloudFront reads.
# CloudFront has no grant on any bucket or key declared here.

locals {
  media_buckets = toset(["intake", "vault", "review"])

  web_origin = var.web_origin != "" ? var.web_origin : (
    var.environment == "production" ? "https://app.${var.domain_name}" : "https://${var.environment}.${var.domain_name}"
  )

  # S3's limit is 20,480 bytes; 1 KB stays free for the statement that
  # scripts/key_emergency.py adds to block a bucket.
  media_policy_limit_bytes = 20480 - 1024
}

resource "aws_s3_bucket" "media" {
  # checkov:skip=CKV_AWS_144:Only the vault is replicated (aws_s3_bucket_replication_configuration.vault). Intake is emptied after 7 days and review files are re-created from the vault.
  for_each = local.media_buckets
  provider = aws.media

  bucket              = "wildframe-${each.key}-${var.environment}-${data.aws_caller_identity.media.account_id}"
  object_lock_enabled = each.key == "vault"

  tags = {
    Name = "wildframe-${each.key}-${var.environment}"
  }

  lifecycle {
    precondition {
      condition     = !var.media_account_enabled || var.media_account_role_arn != ""
      error_message = "media_account_enabled needs media_account_role_arn."
    }
  }
}

resource "aws_s3_bucket_versioning" "media" {
  for_each = local.media_buckets
  provider = aws.media

  bucket = aws_s3_bucket.media[each.key].id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_public_access_block" "media" {
  for_each = local.media_buckets
  provider = aws.media

  bucket = aws_s3_bucket.media[each.key].id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "media" {
  for_each = local.media_buckets
  provider = aws.media

  bucket = aws_s3_bucket.media[each.key].id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

# Bucket keys stay off: the studio key policies are limited by the encryption
# context, which names the object only without a bucket key.
resource "aws_s3_bucket_server_side_encryption_configuration" "media" {
  for_each = local.media_buckets
  provider = aws.media

  bucket = aws_s3_bucket.media[each.key].id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.media_closed.arn
    }
    bucket_key_enabled = false
  }
}

resource "aws_s3_bucket_policy" "media" {
  for_each = local.media_buckets
  provider = aws.media

  bucket = aws_s3_bucket.media[each.key].id
  policy = module.media_policies.bucket_policies[each.key]

  depends_on = [aws_s3_bucket_public_access_block.media]

  lifecycle {
    precondition {
      condition     = length(module.media_policies.bucket_policies[each.key]) <= local.media_policy_limit_bytes
      error_message = "Bucket policy leaves under 1 KB of S3's 20 KB limit: too many studios for one bucket policy (docs/adr/0028)."
    }
  }
}

# Object Lock sits on the vault and its replica only. Writers must send a
# checksum with every part (the AWS SDKs do by default).
resource "aws_s3_bucket_object_lock_configuration" "vault" {
  provider = aws.media

  bucket = aws_s3_bucket.media["vault"].id

  rule {
    default_retention {
      mode = "GOVERNANCE"
      days = 30
    }
  }

  depends_on = [aws_s3_bucket_versioning.media]
}

resource "aws_s3_bucket_cors_configuration" "intake" {
  provider = aws.media

  bucket = aws_s3_bucket.media["intake"].id

  cors_rule {
    allowed_origins = [local.web_origin]
    allowed_methods = ["PUT"]
    allowed_headers = ["content-type", "content-md5", "x-amz-checksum-sha256", "x-amz-sdk-checksum-algorithm"]
    expose_headers  = ["ETag", "x-amz-checksum-sha256"]
    max_age_seconds = 900
  }
}

# Intake holds a copy in transit; vault and review keep their objects, so only
# unfinished uploads are removed there.
resource "aws_s3_bucket_lifecycle_configuration" "media" {
  for_each = local.media_buckets
  provider = aws.media

  bucket = aws_s3_bucket.media[each.key].id

  rule {
    id     = "abort-unfinished-uploads"
    status = "Enabled"

    filter {}

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }

  dynamic "rule" {
    for_each = each.key == "intake" ? [1] : []
    content {
      id     = "expire-intake"
      status = "Enabled"

      filter {}

      expiration {
        days = 7
      }

      abort_incomplete_multipart_upload {
        days_after_initiation = 7
      }

      noncurrent_version_expiration {
        noncurrent_days = 1
      }
    }
  }

  depends_on = [aws_s3_bucket_versioning.media]
}

resource "aws_s3_bucket_notification" "media" {
  for_each = local.media_buckets
  provider = aws.media

  bucket      = aws_s3_bucket.media[each.key].id
  eventbridge = true
}

resource "aws_s3_bucket_logging" "media" {
  for_each = local.media_buckets
  provider = aws.media

  bucket        = aws_s3_bucket.media[each.key].id
  target_bucket = aws_s3_bucket.media_logs.id
  target_prefix = "${each.key}/"
}

# Gateway endpoint: the only route to vault and review objects for the cluster.
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.main.id
  service_name      = "com.amazonaws.${var.aws_region}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = aws_route_table.private[*].id

  tags = {
    Name = "wildframe-${var.environment}-s3"
  }
}

# --- Vault replica -----------------------------------------------------------

resource "aws_s3_bucket" "vault_replica" {
  # checkov:skip=CKV_AWS_144:This bucket is the replica; replicating it again would add a third copy.
  count    = var.dr_enabled ? 1 : 0
  provider = aws.backup

  bucket              = "wildframe-vault-dr-${var.environment}-${data.aws_caller_identity.backup.account_id}"
  object_lock_enabled = true

  tags = {
    Name = "wildframe-vault-dr-${var.environment}"
  }
}

resource "aws_s3_bucket_versioning" "vault_replica" {
  count    = var.dr_enabled ? 1 : 0
  provider = aws.backup

  bucket = aws_s3_bucket.vault_replica[0].id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_object_lock_configuration" "vault_replica" {
  count    = var.dr_enabled ? 1 : 0
  provider = aws.backup

  bucket = aws_s3_bucket.vault_replica[0].id

  rule {
    default_retention {
      mode = "GOVERNANCE"
      days = 30
    }
  }

  depends_on = [aws_s3_bucket_versioning.vault_replica]
}

resource "aws_s3_bucket_public_access_block" "vault_replica" {
  count    = var.dr_enabled ? 1 : 0
  provider = aws.backup

  bucket = aws_s3_bucket.vault_replica[0].id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "vault_replica" {
  count    = var.dr_enabled ? 1 : 0
  provider = aws.backup

  bucket = aws_s3_bucket.vault_replica[0].id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "vault_replica" {
  count    = var.dr_enabled ? 1 : 0
  provider = aws.backup

  bucket = aws_s3_bucket.vault_replica[0].id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.vault_replica_closed[0].arn
    }
    bucket_key_enabled = false
  }
}

resource "aws_s3_bucket_policy" "vault_replica" {
  count    = var.dr_enabled ? 1 : 0
  provider = aws.backup

  bucket = aws_s3_bucket.vault_replica[0].id
  policy = module.media_policies.bucket_policies["replica"]

  depends_on = [aws_s3_bucket_public_access_block.vault_replica]
}

resource "aws_s3_bucket_lifecycle_configuration" "vault_replica" {
  count    = var.dr_enabled ? 1 : 0
  provider = aws.backup

  bucket = aws_s3_bucket.vault_replica[0].id

  rule {
    id     = "abort-unfinished-uploads"
    status = "Enabled"

    filter {}

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }

  depends_on = [aws_s3_bucket_versioning.vault_replica]
}

resource "aws_s3_bucket_notification" "vault_replica" {
  count    = var.dr_enabled ? 1 : 0
  provider = aws.backup

  bucket      = aws_s3_bucket.vault_replica[0].id
  eventbridge = true
}

resource "aws_s3_bucket_logging" "vault_replica" {
  count    = var.dr_enabled ? 1 : 0
  provider = aws.backup

  bucket        = aws_s3_bucket.vault_replica[0].id
  target_bucket = aws_s3_bucket.vault_replica_logs[0].id
  target_prefix = "vault-replica/"
}

# One rule per studio, because each has its own replica key. Delete markers are
# not replicated, and deleting a version is never replicated by S3.
resource "aws_s3_bucket_replication_configuration" "vault" {
  count    = var.dr_enabled && length(var.studio_ids) > 0 ? 1 : 0
  provider = aws.media

  role   = aws_iam_role.media_replication.arn
  bucket = aws_s3_bucket.media["vault"].id

  dynamic "rule" {
    for_each = { for index, id in sort(tolist(var.studio_ids)) : id => index + 1 }
    content {
      id       = "vault-${rule.key}"
      status   = "Enabled"
      priority = rule.value

      filter {
        prefix = "${rule.key}/"
      }

      delete_marker_replication {
        status = "Disabled"
      }

      source_selection_criteria {
        sse_kms_encrypted_objects {
          status = "Enabled"
        }
      }

      destination {
        bucket        = aws_s3_bucket.vault_replica[0].arn
        account       = data.aws_caller_identity.backup.account_id
        storage_class = "STANDARD_IA"

        encryption_configuration {
          replica_kms_key_id = module.studio_key[rule.key].replica_key_arn
        }

        replication_time {
          status = "Enabled"
          time {
            minutes = 15
          }
        }

        metrics {
          status = "Enabled"
          event_threshold {
            minutes = 15
          }
        }
      }
    }
  }

  depends_on = [
    aws_s3_bucket_versioning.media,
    aws_s3_bucket_object_lock_configuration.vault,
    aws_s3_bucket_object_lock_configuration.vault_replica,
  ]
}

# --- Encryption of node volumes ------------------------------------------------

resource "aws_ebs_encryption_by_default" "main" {
  enabled = true
}

resource "aws_ebs_encryption_by_default" "media" {
  count    = var.media_account_enabled ? 1 : 0
  provider = aws.media

  enabled = true
}

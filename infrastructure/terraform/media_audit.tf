# Who touched a master: S3 server access logs and CloudTrail data events.
# No log loop: the trail records the media buckets only, never the buckets the
# logs are written to, and the access-log buckets do not log themselves.

locals {
  audit_trail_name = "wildframe-${var.environment}-media"
  audit_trail_arn  = "arn:aws:cloudtrail:${var.aws_region}:${data.aws_caller_identity.media.account_id}:trail/${local.audit_trail_name}"
}

resource "aws_s3_bucket" "media_logs" {
  # checkov:skip=CKV_AWS_145:S3 server access log delivery does not support SSE-KMS target buckets; SSE-S3 is the only option.
  # checkov:skip=CKV_AWS_144:Access logs are diagnostic; the CloudTrail bucket holds the audit record.
  # checkov:skip=CKV_AWS_18:Terminal log bucket: logging it into itself or another bucket would only move the loop.
  provider = aws.media

  bucket = "wildframe-media-logs-${var.environment}-${data.aws_caller_identity.media.account_id}"
}

resource "aws_s3_bucket" "vault_replica_logs" {
  # checkov:skip=CKV_AWS_145:S3 server access log delivery does not support SSE-KMS target buckets; SSE-S3 is the only option.
  # checkov:skip=CKV_AWS_144:Access logs of the replica are diagnostic and stay in the region of the bucket.
  # checkov:skip=CKV_AWS_18:Terminal log bucket: logging it into itself or another bucket would only move the loop.
  count    = var.dr_enabled ? 1 : 0
  provider = aws.backup

  bucket = "wildframe-media-dr-logs-${var.environment}-${data.aws_caller_identity.backup.account_id}"
}

resource "aws_s3_bucket_versioning" "media_logs" {
  provider = aws.media
  bucket   = aws_s3_bucket.media_logs.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_versioning" "vault_replica_logs" {
  count    = var.dr_enabled ? 1 : 0
  provider = aws.backup
  bucket   = aws_s3_bucket.vault_replica_logs[0].id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_public_access_block" "media_logs" {
  provider = aws.media
  bucket   = aws_s3_bucket.media_logs.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_public_access_block" "vault_replica_logs" {
  count    = var.dr_enabled ? 1 : 0
  provider = aws.backup
  bucket   = aws_s3_bucket.vault_replica_logs[0].id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "media_logs" {
  provider = aws.media
  bucket   = aws_s3_bucket.media_logs.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "vault_replica_logs" {
  count    = var.dr_enabled ? 1 : 0
  provider = aws.backup
  bucket   = aws_s3_bucket.vault_replica_logs[0].id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "media_logs" {
  provider = aws.media
  bucket   = aws_s3_bucket.media_logs.id

  rule {
    id     = "expire-access-logs"
    status = "Enabled"

    filter {}

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }

    expiration {
      days = 365
    }

    noncurrent_version_expiration {
      noncurrent_days = 30
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "vault_replica_logs" {
  count    = var.dr_enabled ? 1 : 0
  provider = aws.backup
  bucket   = aws_s3_bucket.vault_replica_logs[0].id

  rule {
    id     = "expire-access-logs"
    status = "Enabled"

    filter {}

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }

    expiration {
      days = 365
    }

    noncurrent_version_expiration {
      noncurrent_days = 30
    }
  }
}

resource "aws_s3_bucket_notification" "media_logs" {
  provider    = aws.media
  bucket      = aws_s3_bucket.media_logs.id
  eventbridge = true
}

resource "aws_s3_bucket_notification" "vault_replica_logs" {
  count       = var.dr_enabled ? 1 : 0
  provider    = aws.backup
  bucket      = aws_s3_bucket.vault_replica_logs[0].id
  eventbridge = true
}

resource "aws_s3_bucket_policy" "media_logs" {
  provider = aws.media
  bucket   = aws_s3_bucket.media_logs.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = [aws_s3_bucket.media_logs.arn, "${aws_s3_bucket.media_logs.arn}/*"]
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      },
      {
        Sid       = "AllowS3ServerAccessLogs"
        Effect    = "Allow"
        Principal = { Service = "logging.s3.amazonaws.com" }
        Action    = "s3:PutObject"
        Resource  = "${aws_s3_bucket.media_logs.arn}/*"
        Condition = { StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.media.account_id } }
      },
    ]
  })

  depends_on = [aws_s3_bucket_public_access_block.media_logs]
}

resource "aws_s3_bucket_policy" "vault_replica_logs" {
  count    = var.dr_enabled ? 1 : 0
  provider = aws.backup
  bucket   = aws_s3_bucket.vault_replica_logs[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = [aws_s3_bucket.vault_replica_logs[0].arn, "${aws_s3_bucket.vault_replica_logs[0].arn}/*"]
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      },
      {
        Sid       = "AllowS3ServerAccessLogs"
        Effect    = "Allow"
        Principal = { Service = "logging.s3.amazonaws.com" }
        Action    = "s3:PutObject"
        Resource  = "${aws_s3_bucket.vault_replica_logs[0].arn}/*"
        Condition = { StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.backup.account_id } }
      },
    ]
  })

  depends_on = [aws_s3_bucket_public_access_block.vault_replica_logs]
}

# --- CloudTrail ---------------------------------------------------------------

resource "aws_kms_key" "audit" {
  provider = aws.media

  description             = "CloudTrail logs and notifications of the media account"
  deletion_window_in_days = 30
  enable_key_rotation     = true
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "EnableAccountAdministration"
        Effect    = "Allow"
        Principal = { AWS = "arn:aws:iam::${data.aws_caller_identity.media.account_id}:root" }
        Action    = "kms:*"
        Resource  = "*"
      },
      {
        Sid       = "CloudTrailEncrypt"
        Effect    = "Allow"
        Principal = { Service = "cloudtrail.amazonaws.com" }
        Action    = ["kms:GenerateDataKey*", "kms:Decrypt", "kms:DescribeKey"]
        Resource  = "*"
        Condition = { StringEquals = { "aws:SourceArn" = local.audit_trail_arn } }
      },
      {
        Sid       = "CloudWatchLogs"
        Effect    = "Allow"
        Principal = { Service = "logs.${var.aws_region}.amazonaws.com" }
        Action    = ["kms:Encrypt*", "kms:Decrypt*", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:Describe*"]
        Resource  = "*"
        Condition = {
          ArnLike = {
            "kms:EncryptionContext:aws:logs:arn" = [
              for name in ["/wildframe/${var.environment}/media-trail", "/aws/lambda/wildframe-${var.environment}-key-emergency"] :
              "arn:aws:logs:${var.aws_region}:${data.aws_caller_identity.media.account_id}:log-group:${name}"
            ]
          }
        }
      },
    ]
  })
}

resource "aws_s3_bucket" "audit" {
  # checkov:skip=CKV_AWS_144:Governance-mode Object Lock and log file validation cover the trail; a second region is a follow-up with the log account.
  provider = aws.media

  bucket              = "wildframe-media-audit-${var.environment}-${data.aws_caller_identity.media.account_id}"
  object_lock_enabled = true
}

resource "aws_s3_bucket_versioning" "audit" {
  provider = aws.media
  bucket   = aws_s3_bucket.audit.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_object_lock_configuration" "audit" {
  provider = aws.media
  bucket   = aws_s3_bucket.audit.id

  rule {
    default_retention {
      mode = "GOVERNANCE"
      days = 365
    }
  }

  depends_on = [aws_s3_bucket_versioning.audit]
}

resource "aws_s3_bucket_public_access_block" "audit" {
  provider = aws.media
  bucket   = aws_s3_bucket.audit.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "audit" {
  provider = aws.media
  bucket   = aws_s3_bucket.audit.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.audit.arn
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "audit" {
  provider = aws.media
  bucket   = aws_s3_bucket.audit.id

  rule {
    id     = "abort-unfinished-uploads"
    status = "Enabled"

    filter {}

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}

resource "aws_s3_bucket_notification" "audit" {
  provider    = aws.media
  bucket      = aws_s3_bucket.audit.id
  eventbridge = true
}

resource "aws_s3_bucket_logging" "audit" {
  provider      = aws.media
  bucket        = aws_s3_bucket.audit.id
  target_bucket = aws_s3_bucket.media_logs.id
  target_prefix = "audit/"
}

resource "aws_s3_bucket_policy" "audit" {
  provider = aws.media
  bucket   = aws_s3_bucket.audit.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = [aws_s3_bucket.audit.arn, "${aws_s3_bucket.audit.arn}/*"]
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      },
      {
        Sid       = "CloudTrailAclCheck"
        Effect    = "Allow"
        Principal = { Service = "cloudtrail.amazonaws.com" }
        Action    = "s3:GetBucketAcl"
        Resource  = aws_s3_bucket.audit.arn
        Condition = { StringEquals = { "aws:SourceArn" = local.audit_trail_arn } }
      },
      {
        Sid       = "CloudTrailWrite"
        Effect    = "Allow"
        Principal = { Service = "cloudtrail.amazonaws.com" }
        Action    = "s3:PutObject"
        Resource  = "${aws_s3_bucket.audit.arn}/AWSLogs/${data.aws_caller_identity.media.account_id}/*"
        Condition = {
          StringEquals = {
            "aws:SourceArn" = local.audit_trail_arn
            "s3:x-amz-acl"  = "bucket-owner-full-control"
          }
        }
      },
    ]
  })

  depends_on = [aws_s3_bucket_public_access_block.audit]
}

resource "aws_sns_topic" "audit" {
  provider = aws.media

  name              = "${local.audit_trail_name}-trail"
  kms_master_key_id = aws_kms_key.audit.arn
}

resource "aws_sns_topic_policy" "audit" {
  provider = aws.media

  arn = aws_sns_topic.audit.arn
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "cloudtrail.amazonaws.com" }
      Action    = "sns:Publish"
      Resource  = aws_sns_topic.audit.arn
      Condition = { StringEquals = { "aws:SourceArn" = local.audit_trail_arn } }
    }]
  })
}

resource "aws_cloudwatch_log_group" "audit" {
  provider = aws.media

  name              = "/wildframe/${var.environment}/media-trail"
  retention_in_days = 365
  kms_key_id        = aws_kms_key.audit.arn
}

resource "aws_iam_role" "audit_logs" {
  provider = aws.media

  name = "wildframe-${var.environment}-media-trail"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "cloudtrail.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "audit_logs" {
  provider = aws.media

  name = "write-trail-logs"
  role = aws_iam_role.audit_logs.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = "${aws_cloudwatch_log_group.audit.arn}:*"
    }]
  })
}

# Object reads and writes on the media buckets, plus management events, which
# record every change to a key or a bucket policy.
resource "aws_cloudtrail" "media" {
  provider = aws.media

  name                          = local.audit_trail_name
  s3_bucket_name                = aws_s3_bucket.audit.id
  sns_topic_name                = aws_sns_topic.audit.arn
  kms_key_id                    = aws_kms_key.audit.arn
  cloud_watch_logs_group_arn    = "${aws_cloudwatch_log_group.audit.arn}:*"
  cloud_watch_logs_role_arn     = aws_iam_role.audit_logs.arn
  is_multi_region_trail         = true
  include_global_service_events = true
  enable_log_file_validation    = true

  advanced_event_selector {
    name = "management"

    field_selector {
      field  = "eventCategory"
      equals = ["Management"]
    }
  }

  advanced_event_selector {
    name = "media objects"

    field_selector {
      field  = "eventCategory"
      equals = ["Data"]
    }
    field_selector {
      field  = "resources.type"
      equals = ["AWS::S3::Object"]
    }
    field_selector {
      field = "resources.ARN"
      starts_with = concat(
        [for name, arn in local.bucket_arn : "${arn}/"],
        [for bucket in aws_s3_bucket.vault_replica : "${bucket.arn}/"],
      )
    }
  }

  # Who called the key-emergency function.
  dynamic "advanced_event_selector" {
    for_each = aws_lambda_function.media_emergency

    content {
      name = "key emergency calls"

      field_selector {
        field  = "eventCategory"
        equals = ["Data"]
      }
      field_selector {
        field  = "resources.type"
        equals = ["AWS::Lambda::Function"]
      }
      field_selector {
        field  = "resources.ARN"
        equals = [advanced_event_selector.value.arn]
      }
    }
  }

  depends_on = [aws_s3_bucket_policy.audit, aws_sns_topic_policy.audit]
}

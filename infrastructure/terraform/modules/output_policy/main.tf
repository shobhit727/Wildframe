# Deny rules of the released-output bucket. Its default key is the right one, so
# an upload without encryption headers, and every part of a multipart upload, is
# accepted; only a header that is present and wrong is refused (docs/adr/0028).

terraform {
  required_version = ">= 1.0"
}

variable "bucket_arn" {
  description = "Output bucket ARN"
  type        = string
}

variable "key_arn" {
  description = "Output bucket key ARN"
  type        = string
}

locals {
  sse     = "s3:x-amz-server-side-encryption"
  sse_key = "s3:x-amz-server-side-encryption-aws-kms-key-id"

  put_rules = {
    DenySseC            = { Null = { "s3:x-amz-server-side-encryption-customer-algorithm" = "false" } }
    DenyOtherEncryption = { Null = { (local.sse) = "false" }, StringNotEquals = { (local.sse) = "aws:kms" } }
    DenyKmsWithoutKeyId = { StringEquals = { (local.sse) = "aws:kms" }, Null = { (local.sse_key) = "true" } }
    DenyForeignKey      = { Null = { (local.sse_key) = "false" }, StringNotEquals = { (local.sse_key) = var.key_arn } }
  }
}

output "statements" {
  description = "JSON list of bucket policy statements"
  value = jsonencode(concat(
    [
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = [var.bucket_arn, "${var.bucket_arn}/*"]
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      },
      {
        Sid       = "DenyOldTls"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = [var.bucket_arn, "${var.bucket_arn}/*"]
        Condition = { NumericLessThan = { "s3:TlsVersion" = "1.2" } }
      },
    ],
    [for sid, condition in local.put_rules : {
      Sid       = sid
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:PutObject"
      Resource  = "${var.bucket_arn}/*"
      Condition = condition
    }],
  ))
}

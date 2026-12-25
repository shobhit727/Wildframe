# Bucket and key policy documents for the media storage. No providers and no
# resources: inputs are ARNs, outputs are JSON, so every rule can be planned and
# evaluated without an AWS account (../../tests).
#
# Encryption rules and multipart uploads: a multipart upload names its key once,
# when it is created; UploadPart and CompleteMultipartUpload carry no encryption
# headers. Every encryption rule therefore denies only a header that is present
# and wrong ("Null" = "false" next to the negated operator). Requests with no
# header fall to the bucket's default key, on which no principal may generate
# data keys, so they are refused by KMS. See docs/adr/0028.

terraform {
  required_version = ">= 1.0"
}

locals {
  sse       = "s3:x-amz-server-side-encryption"
  sse_key   = "s3:x-amz-server-side-encryption-aws-kms-key-id"
  sse_c     = "s3:x-amz-server-side-encryption-customer-algorithm"
  principal = "aws:PrincipalArn"

  media_root  = "arn:aws:iam::${var.media_account_id}:root"
  backup_root = "arn:aws:iam::${var.backup_account_id}:root"

  # KMS administration only: no Encrypt, Decrypt, GenerateDataKey, ReEncrypt or
  # CreateGrant, so an IAM policy cannot grant use of the key either.
  key_admin_actions = [
    "kms:CancelKeyDeletion", "kms:CreateAlias", "kms:Delete*", "kms:Describe*", "kms:Disable*",
    "kms:Enable*", "kms:Get*", "kms:List*", "kms:Put*", "kms:Revoke*",
    "kms:ScheduleKeyDeletion", "kms:TagResource", "kms:UntagResource", "kms:Update*",
  ]

  # --- Rules shared by several buckets ---------------------------------------

  transport = { for name, arn in var.bucket_arns : name => [
    {
      Sid       = "DenyInsecureTransport"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [arn, "${arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    },
    {
      Sid       = "DenyOldTls"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [arn, "${arn}/*"]
      Condition = { NumericLessThan = { "s3:TlsVersion" = "1.2" } }
    },
  ] }

  header_rules = { for name, arn in var.bucket_arns : name => [
    {
      Sid       = "DenySseC"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:PutObject"
      Resource  = "${arn}/*"
      Condition = { Null = { (local.sse_c) = "false" } }
    },
    {
      Sid       = "DenyOtherEncryption"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:PutObject"
      Resource  = "${arn}/*"
      Condition = {
        Null            = { (local.sse) = "false" }
        StringNotEquals = { (local.sse) = "aws:kms" }
      }
    },
    {
      # aws:kms without a key id would silently use the AWS managed key.
      Sid       = "DenyKmsWithoutKeyId"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:PutObject"
      Resource  = "${arn}/*"
      Condition = {
        StringEquals = { (local.sse) = "aws:kms" }
        Null         = { (local.sse_key) = "true" }
      }
    },
  ] }

  # Each studio writes only under its own prefix, and only with its own key.
  studio_rules = { for name, arn in var.bucket_arns : name => concat(
    [merge(
      { Sid = "DenyUnknownPrefix", Effect = "Deny", Principal = "*", Action = "s3:PutObject" },
      { for k, v in { Resource = "${arn}/*" } : k => v if length(var.studio_ids) == 0 },
      { for k, v in { NotResource = [for id in var.studio_ids : "${arn}/${id}/*"] } : k => v if length(var.studio_ids) > 0 },
    )],
    [for index, id in sort(tolist(var.studio_ids)) : {
      Sid       = "DenyForeignKey${index}"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:PutObject"
      Resource  = "${arn}/${id}/*"
      Condition = {
        Null            = { (local.sse_key) = "false" }
        StringNotEquals = { (local.sse_key) = var.studio_key_arns[id] }
      }
    }],
  ) }

  request_rules = { for name, arn in var.bucket_arns : name => [
    {
      Sid       = "DenyObjectEncryptionChange"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:UpdateObjectEncryption"
      Resource  = "${arn}/*"
      Condition = length(var.rekey_role_arns) == 0 ? {} : { ArnNotLike = { (local.principal) = var.rekey_role_arns } }
    },
    {
      # Applies to presigned requests; the age is that of each request's own
      # signature, so a long multipart upload signs its parts in batches.
      Sid       = "DenyOldSignature"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = "${arn}/*"
      Condition = { NumericGreaterThan = { "s3:signatureAge" = "900000" } }
    },
    {
      Sid       = "DenySignatureV2"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = "${arn}/*"
      Condition = { StringEquals = { "s3:signatureversion" = "AWS" } }
    },
  ] }

  # --- Who may read and write ------------------------------------------------

  readers = {
    intake = [var.role_arns.check]
    vault  = [var.role_arns.check, var.role_arns.encode, var.role_arns.replication]
    review = [var.role_arns.preview, var.role_arns.promotion]
  }
  writers = {
    intake = [var.role_arns.signer]
    vault  = [var.role_arns.check]
    review = [var.role_arns.encode]
  }

  access_rules = { for name in ["intake", "vault", "review"] : name => [
    {
      Sid       = "DenyReadExceptReaders"
      Effect    = "Deny"
      Principal = "*"
      Action = [
        "s3:GetObject", "s3:GetObjectVersion", "s3:GetObjectAttributes",
        "s3:GetObjectVersionAttributes", "s3:GetObjectVersionForReplication",
      ]
      Resource  = "${var.bucket_arns[name]}/*"
      Condition = { ArnNotLike = { (local.principal) = concat(local.readers[name], var.rekey_role_arns) } }
    },
    {
      Sid       = "DenyWriteExceptWriters"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:PutObject"
      Resource  = "${var.bucket_arns[name]}/*"
      Condition = { ArnNotLike = { (local.principal) = local.writers[name] } }
    },
  ] }

  # Object actions only: a deny on bucket configuration would lock out Terraform,
  # which runs outside the VPC. Replication does not use the VPC endpoint and
  # acts through an IAM role, so it is exempted by ARN.
  vpc_exempt = concat([var.role_arns.replication], var.rekey_role_arns)
  vpc_condition = {
    StringNotEquals = { "aws:SourceVpce" = var.vpc_endpoint_id }
    Bool            = { "aws:PrincipalIsAWSService" = "false" }
    ArnNotLike      = { (local.principal) = local.vpc_exempt }
  }
  vpc_rules = { for name in ["vault", "review"] : name => [
    {
      Sid       = "DenyObjectAccessOutsideVpc"
      Effect    = "Deny"
      Principal = "*"
      Action = [
        "s3:GetObject*", "s3:PutObject*", "s3:DeleteObject*", "s3:AbortMultipartUpload",
        "s3:ListMultipartUploadParts", "s3:RestoreObject", "s3:BypassGovernanceRetention",
        "s3:UpdateObjectEncryption",
      ]
      Resource  = "${var.bucket_arns[name]}/*"
      Condition = local.vpc_condition
    },
    {
      Sid       = "DenyListOutsideVpc"
      Effect    = "Deny"
      Principal = "*"
      Action    = ["s3:ListBucket", "s3:ListBucketVersions", "s3:ListBucketMultipartUploads"]
      Resource  = var.bucket_arns[name]
      Condition = merge(local.vpc_condition, {
        ArnNotLike = { (local.principal) = concat(local.vpc_exempt, var.list_admin_arns) }
      })
    },
  ] }

  # --- Object Lock ------------------------------------------------------------

  version_admins = var.lock_admin_arns
  lock_admins    = concat(var.lock_admin_arns, var.rekey_role_arns)

  lock_rules = { for name in ["vault", "replica"] : name => [
    merge(
      {
        Sid       = "DenyVersionDelete"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:DeleteObjectVersion"
        Resource  = "${var.bucket_arns[name]}/*"
      },
      length(local.version_admins) == 0 ? {} : { Condition = { ArnNotLike = { (local.principal) = local.version_admins } } },
    ),
    merge(
      {
        Sid       = "DenyRetentionChange"
        Effect    = "Deny"
        Principal = "*"
        Action    = ["s3:PutObjectRetention", "s3:BypassGovernanceRetention"]
        Resource  = "${var.bucket_arns[name]}/*"
      },
      length(local.lock_admins) == 0 ? {} : { Condition = { ArnNotLike = { (local.principal) = local.lock_admins } } },
    ),
  ] }

  vault_only_rules = [
    {
      # An existing object is never overwritten. ObjectCreationOperation leaves
      # CreateMultipartUpload and UploadPart, which take no condition header.
      Sid       = "DenyOverwrite"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:PutObject"
      Resource  = "${var.bucket_arns.vault}/*"
      Condition = {
        Null = { "s3:if-none-match" = "true" }
        Bool = { "s3:ObjectCreationOperation" = "true" }
      }
    },
    {
      Sid       = "DenyLegalHoldByOthers"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:PutObjectLegalHold"
      Resource  = "${var.bucket_arns.vault}/*"
      Condition = { ArnNotLike = { (local.principal) = concat([var.role_arns.promotion], local.lock_admins) } }
    },
    merge(
      {
        Sid       = "DenyLegalHoldRelease"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:PutObjectLegalHold"
        Resource  = "${var.bucket_arns.vault}/*"
      },
      {
        Condition = merge(
          { StringNotEquals = { "s3:object-lock-legal-hold" = "ON" } },
          length(local.lock_admins) == 0 ? {} : { ArnNotLike = { (local.principal) = local.lock_admins } },
        )
      },
    ),
  ]

  replica_rules = [
    merge(
      {
        Sid       = "DenyRead"
        Effect    = "Deny"
        Principal = "*"
        Action    = ["s3:GetObject", "s3:GetObjectVersion"]
        Resource  = "${var.bucket_arns.replica}/*"
      },
      length(var.lock_admin_arns) == 0 ? {} : { Condition = { ArnNotLike = { (local.principal) = var.lock_admin_arns } } },
    ),
    {
      Sid       = "AllowReplication"
      Effect    = "Allow"
      Principal = { AWS = var.role_arns.replication }
      Action    = ["s3:ReplicateObject", "s3:ReplicateTags"]
      Resource  = "${var.bucket_arns.replica}/*"
    },
  ]

  bucket_statements = {
    intake = concat(
      local.transport.intake, local.header_rules.intake, local.studio_rules.intake,
      local.request_rules.intake, local.access_rules.intake,
    )
    vault = concat(
      local.transport.vault, local.header_rules.vault, local.studio_rules.vault,
      local.request_rules.vault, local.access_rules.vault, local.vpc_rules.vault,
      local.lock_rules.vault, local.vault_only_rules,
    )
    review = concat(
      local.transport.review, local.header_rules.review, local.studio_rules.review,
      local.request_rules.review, local.access_rules.review, local.vpc_rules.review,
    )
    replica = concat(local.transport.replica, local.lock_rules.replica, local.replica_rules)
  }

  # --- Studio keys --------------------------------------------------------------

  via_s3    = "s3.${var.region}.amazonaws.com"
  via_s3_dr = "s3.${var.dr_region}.amazonaws.com"

  key_uses = concat(
    [
      { sid = "Signer", role = var.role_arns.signer, actions = ["kms:GenerateDataKey", "kms:Decrypt"], buckets = ["intake"] },
      { sid = "Check", role = var.role_arns.check, actions = ["kms:GenerateDataKey", "kms:Decrypt"], buckets = ["intake", "vault"] },
      { sid = "Encode", role = var.role_arns.encode, actions = ["kms:GenerateDataKey", "kms:Decrypt"], buckets = ["vault", "review"] },
      { sid = "Preview", role = var.role_arns.preview, actions = ["kms:Decrypt"], buckets = ["review"] },
      { sid = "Promotion", role = var.role_arns.promotion, actions = ["kms:Decrypt"], buckets = ["review"] },
      { sid = "Replication", role = var.role_arns.replication, actions = ["kms:Decrypt"], buckets = ["vault"] },
    ],
    [for arn in var.rekey_role_arns : {
      sid     = "Rekey"
      role    = arn
      actions = ["kms:Encrypt", "kms:Decrypt", "kms:GenerateDataKey", "kms:ReEncrypt*"]
      buckets = ["intake", "vault", "review"]
    }],
  )

  # Only the account root and the key-emergency function may disable or delete a
  # key; other administrators may not.
  key_stop_rules = { for name, root in { media = local.media_root, backup = local.backup_root } : name => {
    Sid       = "DenyKeyStopExceptOwner"
    Effect    = "Deny"
    Principal = "*"
    Action    = ["kms:DisableKey", "kms:ScheduleKeyDeletion"]
    Resource  = "*"
    Condition = { ArnNotLike = { (local.principal) = concat([root], var.key_stop_role_arns) } }
  } }

  deletion_window_rule = {
    Sid       = "DenyShortDeletionWindow"
    Effect    = "Deny"
    Principal = "*"
    Action    = "kms:ScheduleKeyDeletion"
    Resource  = "*"
    Condition = { NumericLessThan = { "kms:ScheduleKeyDeletionPendingWindowInDays" = "30" } }
  }

  studio_key_policies = { for id in var.studio_ids : id => concat(
    [
      {
        Sid       = "Administration"
        Effect    = "Allow"
        Principal = { AWS = local.media_root }
        Action    = local.key_admin_actions
        Resource  = "*"
      },
      local.deletion_window_rule,
      local.key_stop_rules.media,
    ],
    [for use in local.key_uses : {
      Sid       = use.sid
      Effect    = "Allow"
      Principal = { AWS = use.role }
      Action    = use.actions
      Resource  = "*"
      Condition = {
        StringEquals = { "kms:ViaService" = local.via_s3 }
        StringLike = {
          "kms:EncryptionContext:aws:s3:arn" = [for b in use.buckets : "${var.bucket_arns[b]}/${id}/*"]
        }
      }
    }],
  ) }

  replica_key_policies = { for id in var.studio_ids : id => [
    {
      Sid       = "Administration"
      Effect    = "Allow"
      Principal = { AWS = local.backup_root }
      Action    = local.key_admin_actions
      Resource  = "*"
    },
    local.deletion_window_rule,
    local.key_stop_rules.backup,
    {
      Sid       = "Replication"
      Effect    = "Allow"
      Principal = { AWS = var.role_arns.replication }
      Action    = ["kms:Encrypt", "kms:GenerateDataKey"]
      Resource  = "*"
      Condition = {
        StringEquals = { "kms:ViaService" = local.via_s3_dr }
        StringLike   = { "kms:EncryptionContext:aws:s3:arn" = "${var.bucket_arns.replica}/${id}/*" }
      }
    },
  ] }

}

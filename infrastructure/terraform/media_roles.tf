# One role per piece of work on the media buckets, without static keys: a pod
# takes its main-account role through EKS Pod Identity and assumes the matching
# role in the media account. In one-account mode both are the same account.
# Encode jobs narrow their role to one object with a session policy at run time.

locals {
  media_services = toset(["signer", "check", "encode", "preview", "promotion"])

  studio_key_arns = [for key in module.studio_key : key.key_arn]

  bucket_arn = { for name, bucket in aws_s3_bucket.media : name => bucket.arn }

  media_role_statements = {
    signer = [{
      Effect   = "Allow"
      Action   = ["s3:PutObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"]
      Resource = ["${local.bucket_arn.intake}/*"]
    }]
    check = [
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:GetObjectVersion"]
        Resource = ["${local.bucket_arn.intake}/*", "${local.bucket_arn.vault}/*"]
      },
      {
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"]
        Resource = ["${local.bucket_arn.vault}/*"]
      },
    ]
    encode = [
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:GetObjectVersion"]
        Resource = ["${local.bucket_arn.vault}/*"]
      },
      {
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"]
        Resource = ["${local.bucket_arn.review}/*"]
      },
    ]
    preview = [{
      Effect   = "Allow"
      Action   = ["s3:GetObject"]
      Resource = ["${local.bucket_arn.review}/*"]
    }]
    promotion = [
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = ["${local.bucket_arn.review}/*"]
      },
      {
        Effect   = "Allow"
        Action   = ["s3:PutObjectLegalHold"]
        Resource = ["${local.bucket_arn.vault}/*"]
      },
      {
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:AbortMultipartUpload"]
        Resource = ["${aws_s3_bucket.videos.arn}/*"]
      },
      {
        Effect   = "Allow"
        Action   = ["kms:GenerateDataKey", "kms:Decrypt"]
        Resource = [aws_kms_key.s3.arn]
      },
    ]
  }

  # IAM rejects an empty resource list, so these exist only with studios.
  media_role_key_statements = {
    for name in local.media_services : name => length(var.studio_ids) == 0 ? [] : [{
      Effect   = "Allow"
      Action   = contains(["preview", "promotion"], name) ? ["kms:Decrypt"] : ["kms:GenerateDataKey", "kms:Decrypt"]
      Resource = local.studio_key_arns
    }]
  }

  pod_assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "pods.eks.amazonaws.com" }
      Action    = ["sts:AssumeRole", "sts:TagSession"]
    }]
  })
}

resource "aws_iam_role" "media_pod" {
  for_each = local.media_services

  name               = "wildframe-${var.environment}-pod-${each.key}"
  assume_role_policy = local.pod_assume_role_policy
}

resource "aws_iam_role_policy" "media_pod" {
  for_each = local.media_services

  name = "assume-media-role"
  role = aws_iam_role.media_pod[each.key].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["sts:AssumeRole"]
      Resource = [aws_iam_role.media[each.key].arn]
    }]
  })
}

resource "aws_iam_role" "media" {
  for_each = local.media_services
  provider = aws.media

  name = "wildframe-${var.environment}-media-${each.key}"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { AWS = aws_iam_role.media_pod[each.key].arn }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "media" {
  for_each = local.media_services
  provider = aws.media

  name = "media-${each.key}"
  role = aws_iam_role.media[each.key].id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = concat(local.media_role_statements[each.key], local.media_role_key_statements[each.key])
  })
}

# Pods get their role once the chart names a service account for the work.
resource "aws_eks_addon" "pod_identity" {
  count = length(var.media_pod_service_accounts) > 0 ? 1 : 0

  cluster_name = aws_eks_cluster.main.name
  addon_name   = "eks-pod-identity-agent"
}

resource "aws_eks_pod_identity_association" "media" {
  for_each = var.media_pod_service_accounts

  cluster_name    = aws_eks_cluster.main.name
  namespace       = each.value.namespace
  service_account = each.value.service_account
  role_arn        = aws_iam_role.media_pod[each.key].arn
}

# --- Replication -------------------------------------------------------------

resource "aws_iam_role" "media_replication" {
  provider = aws.media

  name = "wildframe-${var.environment}-media-replication"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "s3.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "media_replication" {
  count    = var.dr_enabled && length(var.studio_ids) > 0 ? 1 : 0
  provider = aws.media

  name = "replicate-vault"
  role = aws_iam_role.media_replication.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:GetReplicationConfiguration", "s3:ListBucket"]
        Resource = [local.bucket_arn.vault]
      },
      {
        Effect = "Allow"
        Action = [
          "s3:GetObjectVersionForReplication", "s3:GetObjectVersionAcl", "s3:GetObjectVersionTagging",
          "s3:GetObjectRetention", "s3:GetObjectLegalHold",
        ]
        Resource = ["${local.bucket_arn.vault}/*"]
      },
      {
        Effect   = "Allow"
        Action   = ["s3:ReplicateObject", "s3:ReplicateTags"]
        Resource = ["${aws_s3_bucket.vault_replica[0].arn}/*"]
      },
      {
        Effect   = "Allow"
        Action   = ["kms:Decrypt"]
        Resource = local.studio_key_arns
      },
      {
        Effect   = "Allow"
        Action   = ["kms:Encrypt", "kms:GenerateDataKey"]
        Resource = [for key in module.studio_key : key.replica_key_arn]
      },
    ]
  })
}

# --- Platform owner: key emergencies (docs/runbooks/key-emergency.md) --------
# Exists only when owner_principal_arns is set. No waiting time and no second
# approval; CloudTrail records every call. It can stop and replace keys and block
# buckets. It holds no permission to read or decrypt a file.

resource "aws_iam_role" "media_owner" {
  count    = length(var.owner_principal_arns) > 0 ? 1 : 0
  provider = aws.media

  name                 = "wildframe-${var.environment}-owner-emergency"
  max_session_duration = 3600
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { AWS = var.owner_principal_arns }
      Action    = "sts:AssumeRole"
      Condition = { Bool = { "aws:MultiFactorAuthPresent" = "true" } }
    }]
  })
}

resource "aws_iam_role_policy" "media_owner" {
  count    = length(var.owner_principal_arns) > 0 ? 1 : 0
  provider = aws.media

  name = "key-emergency"
  role = aws_iam_role.media_owner[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "StopAndReplaceKeys"
        Effect = "Allow"
        Action = [
          "kms:DescribeKey", "kms:GetKeyPolicy", "kms:DisableKey", "kms:EnableKey",
          "kms:EnableKeyRotation", "kms:PutKeyPolicy", "kms:TagResource", "kms:UpdateAlias",
        ]
        Resource = [
          "arn:aws:kms:${var.aws_region}:${data.aws_caller_identity.media.account_id}:key/*",
          "arn:aws:kms:${var.aws_region}:${data.aws_caller_identity.media.account_id}:alias/wildframe-${var.environment}-studio/*",
        ]
      },
      {
        # CreateKey and ListAliases take no resource restriction.
        Sid      = "CreateKeys"
        Effect   = "Allow"
        Action   = ["kms:CreateKey", "kms:ListAliases"]
        Resource = ["*"]
      },
      {
        Sid      = "BlockBuckets"
        Effect   = "Allow"
        Action   = ["s3:GetBucketPolicy", "s3:PutBucketPolicy"]
        Resource = [for name, arn in local.bucket_arn : arn]
      },
      {
        # Object names and version ids for a manifest; no contents.
        Sid      = "ListVersions"
        Effect   = "Allow"
        Action   = ["s3:ListBucketVersions"]
        Resource = [for name, arn in local.bucket_arn : arn]
      },
      {
        Sid      = "Manifests"
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:GetObject"]
        Resource = ["${aws_s3_bucket.media_logs.arn}/rekey/*"]
      },
      {
        Sid      = "RevokeSessions"
        Effect   = "Allow"
        Action   = ["iam:PutRolePolicy", "iam:DeleteRolePolicy", "iam:GetRolePolicy"]
        Resource = concat([for role in aws_iam_role.media : role.arn], [aws_iam_role.media_replication.arn])
      },
      {
        Sid      = "RunReEncryption"
        Effect   = "Allow"
        Action   = ["iam:PassRole"]
        Resource = [aws_iam_role.media_rekey[0].arn]
      },
      {
        Sid      = "BatchJobs"
        Effect   = "Allow"
        Action   = ["s3:CreateJob", "s3:DescribeJob", "s3:ListJobs", "s3:UpdateJobStatus"]
        Resource = ["*"]
      },
    ]
  })
}

# Only S3 Batch Operations can assume this; it changes keys and locks, and has no
# GetObject on any media bucket.
resource "aws_iam_role" "media_rekey" {
  count    = length(var.owner_principal_arns) > 0 ? 1 : 0
  provider = aws.media

  name = "wildframe-${var.environment}-media-rekey"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "batchoperations.s3.amazonaws.com" }
      Action    = "sts:AssumeRole"
      Condition = { StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.media.account_id } }
    }]
  })
}

resource "aws_iam_role_policy" "media_rekey" {
  count    = length(var.owner_principal_arns) > 0 ? 1 : 0
  provider = aws.media

  name = "re-encrypt"
  role = aws_iam_role.media_rekey[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(
      [
        {
          Effect = "Allow"
          Action = [
            "s3:UpdateObjectEncryption", "s3:PutObjectLegalHold",
            "s3:PutObjectRetention", "s3:BypassGovernanceRetention",
          ]
          Resource = [for name, arn in local.bucket_arn : "${arn}/*"]
        },
        {
          # Manifests and completion reports.
          Effect   = "Allow"
          Action   = ["s3:GetObject", "s3:PutObject"]
          Resource = ["${aws_s3_bucket.media_logs.arn}/rekey/*"]
        },
      ],
      length(var.studio_ids) == 0 ? [] : [{
        Effect   = "Allow"
        Action   = ["kms:Encrypt", "kms:Decrypt", "kms:GenerateDataKey", "kms:ReEncrypt*"]
        Resource = local.studio_key_arns
      }],
    )
  })
}

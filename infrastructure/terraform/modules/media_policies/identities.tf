# IAM policies of the three roles used in a key emergency (docs/adr/0028).

locals {
  function_name = "${var.name_prefix}-key-emergency"
  function_arn  = "arn:aws:lambda:${var.region}:${var.media_account_id}:function:${local.function_name}"
  key_arns      = "arn:aws:kms:${var.region}:${var.media_account_id}:key/*"
  alias_arns    = "arn:aws:kms:${var.region}:${var.media_account_id}:alias/${var.name_prefix}-studio/*"
  live_buckets  = [var.bucket_arns.intake, var.bucket_arns.vault, var.bucket_arns.review]
  live_objects  = [for arn in local.live_buckets : "${arn}/*"]

  identity_statements = {
    # S3 Batch Operations, re-encrypting stored files. The actions are the ones
    # the AWS pages of the three job types list.
    rekey = concat(
      [
        {
          Sid      = "UpdateEncryption"
          Effect   = "Allow"
          Action   = ["s3:GetObject", "s3:GetObjectVersion", "s3:UpdateObjectEncryption"]
          Resource = local.live_objects
        },
        {
          # It reads the media, so it must not be able to make a copy of it.
          Sid       = "DenyCopies"
          Effect    = "Deny"
          Action    = ["s3:PutObject"]
          Resource  = ["*"]
          Condition = { Null = { "s3:x-amz-copy-source" = "false" } }
        },
        {
          # Retention and legal-hold jobs check that the bucket has Object Lock.
          Sid      = "ReadLockConfiguration"
          Effect   = "Allow"
          Action   = ["s3:GetBucketObjectLockConfiguration"]
          Resource = [var.bucket_arns.vault]
        },
        {
          Sid      = "LockAndUnlock"
          Effect   = "Allow"
          Action   = ["s3:PutObjectLegalHold", "s3:PutObjectRetention", "s3:BypassGovernanceRetention"]
          Resource = ["${var.bucket_arns.vault}/*"]
        },
        {
          Sid      = "ManifestsAndReports"
          Effect   = "Allow"
          Action   = ["s3:GetObject", "s3:GetObjectVersion", "s3:PutObject"]
          Resource = ["${var.logs_bucket_arn}/rekey/*"]
        },
      ],
      length(var.studio_ids) == 0 ? [] : [{
        Sid      = "StudioKeys"
        Effect   = "Allow"
        Action   = ["kms:Encrypt", "kms:Decrypt", "kms:GenerateDataKey", "kms:ReEncrypt*"]
        Resource = [for id in sort(tolist(var.studio_ids)) : var.studio_key_arns[id]]
      }],
    )

    # The platform owner: call the key-emergency function and nothing else. The
    # denies hold even if a bucket or key policy names this role.
    owner = [
      {
        Sid      = "CallTheEmergencyFunction"
        Effect   = "Allow"
        Action   = ["lambda:InvokeFunction"]
        Resource = [local.function_arn]
      },
      {
        Sid       = "DenyEverythingElse"
        Effect    = "Deny"
        NotAction = ["lambda:InvokeFunction"]
        Resource  = ["*"]
      },
      {
        Sid         = "DenyOtherFunctions"
        Effect      = "Deny"
        Action      = ["lambda:InvokeFunction"]
        NotResource = [local.function_arn]
      },
    ]

    # The function: stop and replace keys, block buckets, revoke sessions.
    function = [
      {
        Sid      = "ReadKeys"
        Effect   = "Allow"
        Action   = ["kms:DescribeKey", "kms:GetKeyPolicy", "kms:ListResourceTags"]
        Resource = [local.key_arns]
      },
      {
        Sid       = "StopStudioKeys"
        Effect    = "Allow"
        Action    = ["kms:DisableKey"]
        Resource  = [local.key_arns]
        Condition = { Null = { "aws:ResourceTag/Studio" = "false" } }
      },
      {
        # No tag condition: it acts on a key created seconds earlier, and a tag
        # can take minutes to count for authorization. UpdateAlias is bounded by
        # the studio alias, which it also needs.
        Sid      = "RotateAndMoveStudioKeys"
        Effect   = "Allow"
        Action   = ["kms:EnableKeyRotation", "kms:UpdateAlias"]
        Resource = [local.key_arns, local.alias_arns]
      },
      {
        # CreateKey takes no resource restriction. PutKeyPolicy is for the
        # lockout check AWS makes when a new key is given its policy.
        Sid      = "CreateReplacementKeys"
        Effect   = "Allow"
        Action   = ["kms:CreateKey", "kms:TagResource", "kms:PutKeyPolicy"]
        Resource = ["*"]
      },
      {
        Sid      = "BucketRules"
        Effect   = "Allow"
        Action   = ["s3:GetBucketPolicy", "s3:PutBucketPolicy"]
        Resource = local.live_buckets
      },
      {
        Sid      = "RevokeSessions"
        Effect   = "Allow"
        Action   = ["iam:PutRolePolicy"]
        Resource = [for name, arn in var.role_arns : arn]
      },
      {
        Sid    = "NeverReadOrDestroy"
        Effect = "Deny"
        Action = [
          "s3:GetObject*", "s3:PutObject*", "s3:DeleteObject*", "s3:BypassGovernanceRetention",
          "kms:Decrypt", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:CreateGrant",
          "kms:ScheduleKeyDeletion",
        ]
        Resource = ["*"]
      },
    ]
  }
}

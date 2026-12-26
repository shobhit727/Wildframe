# Wiring of the media storage, planned with mocked providers: no credentials and
# no AWS account. The policy rules themselves are evaluated in
# test_media_policies.py.

mock_provider "aws" {}
mock_provider "aws" {
  alias = "dr"
}
mock_provider "aws" {
  alias = "media"
}
mock_provider "aws" {
  alias = "backup"
}
mock_provider "kubernetes" {}
mock_provider "helm" {}
mock_provider "random" {}
mock_provider "tls" {}

variables {
  environment                    = "development"
  domain_name                    = "example.com"
  eks_public_access_cidrs        = ["0.0.0.0/0"]
  cloudfront_acm_certificate_arn = ""
}

run "one_account_without_studios" {
  command = plan

  assert {
    condition     = length(aws_ebs_encryption_by_default.media) == 0 && aws_ebs_encryption_by_default.main.enabled
    error_message = "One-account mode sets EBS encryption by default once."
  }
  assert {
    condition     = length(aws_s3_bucket_replication_configuration.vault) == 0 && length(aws_iam_role.media_owner) == 0
    error_message = "Without studios or an owner principal there is no replication rule and no owner role."
  }
  assert {
    condition = alltrue([for b in aws_s3_bucket_public_access_block.media :
    b.block_public_acls && b.block_public_policy && b.ignore_public_acls && b.restrict_public_buckets])
    error_message = "Every media bucket blocks public access."
  }
  assert {
    condition     = one(aws_s3_bucket_cors_configuration.intake.cors_rule).allowed_origins == toset(["https://development.example.com"])
    error_message = "Only the web origin may upload from a browser."
  }
  assert {
    condition     = contains(one(aws_s3_bucket_cors_configuration.intake.cors_rule).expose_headers, "ETag")
    error_message = "The browser needs the ETag of each part."
  }
  assert {
    condition     = alltrue([for c in aws_s3_bucket_lifecycle_configuration.media : anytrue([for r in c.rule : length(r.abort_incomplete_multipart_upload) > 0])])
    error_message = "Unfinished uploads are aborted."
  }
  assert {
    condition     = aws_s3_bucket.media["vault"].object_lock_enabled && !aws_s3_bucket.media["intake"].object_lock_enabled
    error_message = "Object Lock is on the vault only."
  }
}

run "two_accounts_with_studios_and_owner" {
  command = plan

  variables {
    environment             = "production"
    media_account_enabled   = true
    media_account_role_arn  = "arn:aws:iam::222222222222:role/terraform"
    backup_account_role_arn = "arn:aws:iam::333333333333:role/terraform"
    studio_ids              = ["studio-a", "studio-b"]
    owner_principal_arns    = ["arn:aws:iam::222222222222:user/owner"]
  }

  assert {
    condition     = length(aws_ebs_encryption_by_default.media) == 1 && length(module.studio_key) == 2
    error_message = "Two-account mode covers the media account and makes one key per studio."
  }
  assert {
    condition     = length(aws_s3_bucket_replication_configuration.vault[0].rule) == 2
    error_message = "One replication rule per studio."
  }
  assert {
    condition     = one(aws_s3_bucket_cors_configuration.intake.cors_rule).allowed_origins == toset(["https://app.example.com"])
    error_message = "Production uploads come from the app host."
  }
  assert {
    condition     = length(aws_iam_role.media_owner) == 1 && jsondecode(aws_iam_role.media_owner[0].assume_role_policy).Statement[0].Condition.Bool["aws:MultiFactorAuthPresent"] == "true"
    error_message = "The owner role requires two-step sign-in."
  }
}

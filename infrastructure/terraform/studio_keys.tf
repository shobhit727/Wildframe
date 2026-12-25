# Providers for the media and backup accounts, the S3 policy documents and one
# KMS key per studio (docs/adr/0028). With media_account_enabled = false, both
# aliases are the main account.

provider "aws" {
  alias  = "media"
  region = var.aws_region

  dynamic "assume_role" {
    for_each = var.media_account_enabled ? [var.media_account_role_arn] : []
    content {
      role_arn = assume_role.value
    }
  }

  default_tags {
    tags = {
      Application = "wildframe"
      Environment = var.environment
      ManagedBy   = "terraform"
    }
  }
}

# Vault replica: second region, and the backup account when one is configured.
provider "aws" {
  alias  = "backup"
  region = var.dr_region

  dynamic "assume_role" {
    for_each = var.backup_account_role_arn == "" ? [] : [var.backup_account_role_arn]
    content {
      role_arn = assume_role.value
    }
  }

  default_tags {
    tags = {
      Application = "wildframe"
      Environment = var.environment
      ManagedBy   = "terraform"
      Purpose     = "disaster-recovery"
    }
  }
}

data "aws_caller_identity" "media" {
  provider = aws.media
}

data "aws_caller_identity" "backup" {
  provider = aws.backup
}

module "media_policies" {
  source = "./modules/media_policies"

  region            = var.aws_region
  dr_region         = var.dr_region
  media_account_id  = data.aws_caller_identity.media.account_id
  backup_account_id = data.aws_caller_identity.backup.account_id

  bucket_arns = {
    intake  = aws_s3_bucket.media["intake"].arn
    vault   = aws_s3_bucket.media["vault"].arn
    review  = aws_s3_bucket.media["review"].arn
    replica = var.dr_enabled ? aws_s3_bucket.vault_replica[0].arn : "arn:aws:s3:::wildframe-vault-replica-disabled"
  }

  studio_ids      = var.studio_ids
  studio_key_arns = { for id, key in module.studio_key : id => key.key_arn }

  role_arns = {
    signer      = aws_iam_role.media["signer"].arn
    check       = aws_iam_role.media["check"].arn
    encode      = aws_iam_role.media["encode"].arn
    preview     = aws_iam_role.media["preview"].arn
    promotion   = aws_iam_role.media["promotion"].arn
    replication = aws_iam_role.media_replication.arn
  }

  rekey_role_arns = aws_iam_role.media_rekey[*].arn
  name_prefix     = "wildframe-${var.environment}"
  logs_bucket_arn = aws_s3_bucket.media_logs.arn

  key_stop_role_arns = aws_iam_role.media_emergency[*].arn
  lock_admin_arns    = var.vault_lock_admin_arns
  vpc_endpoint_id    = aws_vpc_endpoint.s3.id

  # An administrator makes the re-encryption manifests from a workstation.
  list_admin_arns = concat(var.vault_lock_admin_arns, var.owner_principal_arns)
}

module "studio_key" {
  source   = "./modules/studio_key"
  for_each = var.studio_ids

  providers = {
    aws         = aws.media
    aws.replica = aws.backup
  }

  name            = "wildframe-${var.environment}"
  studio_id       = each.value
  policy          = module.media_policies.studio_key_policies[each.value]
  replica_policy  = module.media_policies.replica_key_policies[each.value]
  replica_enabled = var.dr_enabled
}

# Default key of the three media buckets and of the replica: nobody may use it.
resource "aws_kms_key" "media_closed" {
  provider = aws.media

  description             = "Default key of the media buckets; uploads must name a studio key"
  deletion_window_in_days = 30
  enable_key_rotation     = true
  policy                  = module.media_policies.closed_key_policies["media"]

  tags = {
    Name = "wildframe-${var.environment}-media-closed"
  }
}

resource "aws_kms_alias" "media_closed" {
  provider = aws.media

  name          = "alias/wildframe-${var.environment}-media-closed"
  target_key_id = aws_kms_key.media_closed.key_id
}

resource "aws_kms_key" "vault_replica_closed" {
  count    = var.dr_enabled ? 1 : 0
  provider = aws.backup

  description             = "Default key of the vault replica; replication names a studio replica key"
  deletion_window_in_days = 30
  enable_key_rotation     = true
  policy                  = module.media_policies.closed_key_policies["backup"]

  tags = {
    Name = "wildframe-${var.environment}-vault-replica-closed"
  }
}

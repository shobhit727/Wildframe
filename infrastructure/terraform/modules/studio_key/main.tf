# One studio's keys: the key for its files and the key for their replica.

terraform {
  required_version = ">= 1.0"

  required_providers {
    aws = {
      source                = "hashicorp/aws"
      version               = "~> 5.0"
      configuration_aliases = [aws.replica]
    }
  }
}

variable "name" {
  description = "Prefix of the alias, e.g. wildframe-production"
  type        = string
}

variable "studio_id" {
  description = "Studio id"
  type        = string
}

variable "policy" {
  description = "Key policy"
  type        = string
}

variable "replica_policy" {
  description = "Replica key policy"
  type        = string
}

variable "replica_enabled" {
  description = "Create the replica key"
  type        = bool
}

resource "aws_kms_key" "this" {
  description             = "Media files of studio ${var.studio_id}"
  deletion_window_in_days = 30
  enable_key_rotation     = true
  policy                  = var.policy

  tags = {
    Name   = "${var.name}-studio-${var.studio_id}"
    Studio = var.studio_id
  }

  # The emergency script disables keys; an apply must not enable them again. A
  # deleted key makes its files unreadable for ever, so removing a studio id from
  # studio_ids must not schedule one.
  lifecycle {
    # The script records on a replacement key which key it replaces; an apply
    # after the key is imported must keep that tag.
    ignore_changes  = [is_enabled, tags["Replaces"], tags_all["Replaces"]]
    prevent_destroy = true
  }
}

resource "aws_kms_alias" "this" {
  name          = "alias/${var.name}-studio/${var.studio_id}"
  target_key_id = aws_kms_key.this.key_id
}

resource "aws_kms_key" "replica" {
  count    = var.replica_enabled ? 1 : 0
  provider = aws.replica

  description             = "Replica of the media files of studio ${var.studio_id}"
  deletion_window_in_days = 30
  enable_key_rotation     = true
  policy                  = var.replica_policy

  lifecycle {
    prevent_destroy = true
  }

  tags = {
    Name   = "${var.name}-studio-${var.studio_id}-replica"
    Studio = var.studio_id
  }
}

resource "aws_kms_alias" "replica" {
  count    = var.replica_enabled ? 1 : 0
  provider = aws.replica

  name          = "alias/${var.name}-studio-replica/${var.studio_id}"
  target_key_id = aws_kms_key.replica[0].key_id
}

output "key_arn" {
  description = "ARN of the studio key"
  value       = aws_kms_key.this.arn
}

output "replica_key_arn" {
  description = "ARN of the replica key, empty without a replica"
  value       = var.replica_enabled ? aws_kms_key.replica[0].arn : ""
}

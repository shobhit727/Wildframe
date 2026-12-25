variable "region" {
  description = "Region of the intake, vault and review buckets"
  type        = string
}

variable "dr_region" {
  description = "Region of the vault replica"
  type        = string
}

variable "media_account_id" {
  description = "Account that owns intake, vault, review and their keys"
  type        = string
}

variable "backup_account_id" {
  description = "Account that owns the vault replica and its keys"
  type        = string
}

variable "bucket_arns" {
  description = "Bucket ARNs"
  type = object({
    intake  = string
    vault   = string
    review  = string
    replica = string
  })
}

variable "studio_ids" {
  description = "Studios that have a key; also the object key prefixes that accept uploads"
  type        = set(string)
}

variable "studio_key_arns" {
  description = "Studio id to the ARN of its current key"
  type        = map(string)
}

variable "role_arns" {
  description = "Roles that work on the buckets"
  type = object({
    signer      = string
    check       = string
    encode      = string
    preview     = string
    promotion   = string
    replication = string
  })
}

variable "rekey_role_arns" {
  description = "Role of the emergency re-encryption batch job; empty list when no owner role is configured"
  type        = list(string)
  default     = []
}

variable "key_stop_role_arns" {
  description = "Role of the key-emergency function; empty list when no owner is configured"
  type        = list(string)
  default     = []
}

variable "lock_admin_arns" {
  description = "Principals allowed to shorten retention, lift legal holds and delete object versions; normally none"
  type        = list(string)
  default     = []
}

variable "vpc_endpoint_id" {
  description = "S3 VPC endpoint the vault and review buckets are reached through"
  type        = string
}

variable "name_prefix" {
  description = "Prefix of names, e.g. wildframe-production"
  type        = string
}

variable "logs_bucket_arn" {
  description = "Bucket that holds the manifests of the re-encryption batch job"
  type        = string
}

variable "list_admin_arns" {
  description = "Principals that may list object names and versions from outside the VPC"
  type        = list(string)
  default     = []
}

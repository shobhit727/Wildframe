# Terraform variables for Wildframe infrastructure

variable "aws_region" {
  description = "AWS region for resources"
  type        = string
  default     = "us-east-1"
}

variable "environment" {
  description = "Environment name (development, staging, production)"
  type        = string
  validation {
    condition     = contains(["development", "staging", "production"], var.environment)
    error_message = "Environment must be development, staging, or production."
  }
}

variable "vpc_cidr_block" {
  description = "CIDR block for VPC"
  type        = string
  default     = "10.0.0.0/16"
}

variable "availability_zones" {
  description = "Availability zones for resources"
  type        = list(string)
  default     = ["us-east-1a", "us-east-1b", "us-east-1c"]
}

variable "kubernetes_version" {
  description = "Kubernetes version for EKS (use a currently supported version)"
  type        = string
  default     = "1.31"

  validation {
    condition     = contains(["1.30", "1.31", "1.32"], var.kubernetes_version)
    error_message = "Kubernetes version must be a supported EKS version: 1.30, 1.31, or 1.32. Update this validation when new versions are supported."
  }
}

variable "eks_desired_size" {
  description = "Desired number of EKS nodes"
  type        = number
  default     = 5
}

variable "eks_min_size" {
  description = "Minimum number of EKS nodes"
  type        = number
  default     = 3
}

variable "eks_max_size" {
  description = "Maximum number of EKS nodes"
  type        = number
  default     = 20
}

variable "eks_instance_types" {
  description = "Instance types for EKS nodes"
  type        = list(string)
  default     = ["t3.xlarge", "t3.2xlarge"]
}

variable "eks_disk_size" {
  description = "Disk size for EKS nodes in GB"
  type        = number
  default     = 100
}

variable "db_instance_count" {
  description = "Number of RDS instances in cluster"
  type        = number
  default     = 2
}

variable "db_instance_class" {
  description = "RDS instance class"
  type        = string
  default     = "db.r6g.xlarge"
}

variable "db_master_username" {
  description = "RDS master username"
  type        = string
  sensitive   = true
  default     = "postgres"
}

variable "db_backup_retention" {
  description = "RDS backup retention period in days (production minimum: 7)"
  type        = number
  default     = 30

  validation {
    condition     = var.db_backup_retention >= 7
    error_message = "Backup retention must be at least 7 days (#361)."
  }
}

variable "postgres_version" {
  description = "Aurora PostgreSQL engine version (keep on a supported major)"
  type        = string
  default     = "15.6"
}

variable "redis_node_type" {
  description = "Redis node type"
  type        = string
  default     = "cache.r6g.xlarge"
}

variable "redis_num_nodes" {
  description = "Number of Redis nodes"
  type        = number
  default     = 3
}

variable "redis_version" {
  description = "Redis engine version"
  type        = string
  default     = "7.0"
}

variable "redis_multi_az" {
  description = "Enable multi-AZ for Redis"
  type        = bool
  default     = true
}

variable "domain_name" {
  description = "Domain name for the platform"
  type        = string
  default     = "wildframe.com"
}

variable "private_subnet_cidrs" {
  description = "CIDR blocks for private subnets"
  type        = list(string)
  default     = ["10.0.1.0/24", "10.0.2.0/24", "10.0.3.0/24"]
}

variable "public_subnet_cidrs" {
  description = "CIDR blocks for public subnets"
  type        = list(string)
  default     = ["10.0.101.0/24", "10.0.102.0/24", "10.0.103.0/24"]
}

variable "db_master_password_length" {
  description = "Length of the generated RDS master password"
  type        = number
  default     = 32
}

variable "eks_public_access_cidrs" {
  description = <<-EOT
    CIDRs allowed to reach the EKS public endpoint (#355/#326/#327).
    No default on purpose: operators must set this consciously (e.g. corporate
    egress ranges). Use ["0.0.0.0/0"] only for throwaway sandboxes.
  EOT
  type        = list(string)
}

variable "cloudfront_acm_certificate_arn" {
  description = "ACM certificate ARN (us-east-1) for the video distribution; empty = CloudFront default cert (#333)"
  type        = string
  default     = ""
}

variable "manage_terraform_state_bucket" {
  description = "Set true once (bootstrap) to declare hardened state bucket + lock table (#380/#356/#329)"
  type        = bool
  default     = false
}

variable "tags" {
  description = "Common tags for all resources"
  type        = map(string)
  default = {
    Project    = "Wildframe"
    ManagedBy  = "Terraform"
    CostCenter = "Engineering"
  }
}

# ---------------------------------------------------------------------------
# Disaster recovery (RPO 15 min, RTO 4 h, cross-region). See dr.tf and
# docs/runbooks/disaster-recovery.md.
# ---------------------------------------------------------------------------

variable "dr_enabled" {
  description = "Create cross-region backup copies and the S3 replica in dr_region. Keep true for production; staging/development may set false to save cost."
  type        = bool
  default     = true
}

variable "dr_region" {
  description = "AWS region that receives cross-region backup copies and S3 replicas. Must differ from aws_region."
  type        = string
  default     = "us-west-2"
}

variable "dr_backup_schedule" {
  description = "AWS Backup cron expression for the Aurora snapshot that is copied to dr_region (AWS Backup minimum is hourly)."
  type        = string
  default     = "cron(0 * * * ? *)"
}

variable "dr_backup_retention_days" {
  description = "Days a cross-region Aurora recovery point is kept in the DR vault"
  type        = number
  default     = 35

  validation {
    condition     = var.dr_backup_retention_days >= 7
    error_message = "DR backup retention must be at least 7 days."
  }
}

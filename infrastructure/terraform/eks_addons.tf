# EKS add-ons the chart depends on, and the roles its pods take.

variable "vpc_cni_addon_versions" {
  description = "VPC CNI add-on version per Kubernetes version, from the version list in the EKS user guide (managing-vpc-cni)"
  type        = map(string)
  default = {
    "1.35" = "v1.23.2-eksbuild.12"
    "1.36" = "v1.23.2-eksbuild.12"
    "1.37" = "v1.23.2-eksbuild.12"
  }
}

variable "pod_identity_agent_addon_version" {
  description = "eks-pod-identity-agent add-on version; null takes the EKS default for the cluster version (the EKS user guide lists no current one)"
  type        = string
  default     = null
}

variable "uploads_bucket_name" {
  description = "Bucket uploads-service writes to; must equal its S3_BUCKET setting"
  type        = string
  default     = "wildframe-uploads"
}

# Without enableNetworkPolicy the VPC CNI ignores every NetworkPolicy object.
resource "aws_eks_addon" "vpc_cni" {
  cluster_name  = aws_eks_cluster.main.name
  addon_name    = "vpc-cni"
  addon_version = lookup(var.vpc_cni_addon_versions, var.kubernetes_version, null)

  configuration_values = jsonencode({
    enableNetworkPolicy = "true"
  })

  # A new cluster already runs the self-managed CNI; the add-on takes it over.
  resolve_conflicts_on_create = "OVERWRITE"
  resolve_conflicts_on_update = "PRESERVE"

  lifecycle {
    precondition {
      condition     = contains(keys(var.vpc_cni_addon_versions), var.kubernetes_version)
      error_message = "vpc_cni_addon_versions has no entry for this kubernetes_version; add it from the EKS user guide."
    }
  }
}

resource "aws_eks_addon" "pod_identity" {
  cluster_name  = aws_eks_cluster.main.name
  addon_name    = "eks-pod-identity-agent"
  addon_version = var.pod_identity_agent_addon_version
}

# --- Pod roles ---------------------------------------------------------------
# One role per service account that calls AWS (docs/adr/0001). The chart names
# each service account after its service.

locals {
  pod_role_statements = {
    "uploads-service" = [{
      Effect = "Allow"
      Action = [
        "s3:PutObject",
        "s3:GetObject",
        "s3:DeleteObject",
        "s3:AbortMultipartUpload",
        "s3:ListMultipartUploadParts",
      ]
      Resource = ["arn:aws:s3:::${var.uploads_bucket_name}/*"]
      }, {
      # Without it S3 answers 403, not 404, for a missing object.
      Effect   = "Allow"
      Action   = ["s3:ListBucket"]
      Resource = ["arn:aws:s3:::${var.uploads_bucket_name}"]
    }]
    "media-pipeline" = [{
      Effect   = "Allow"
      Action   = ["cloudfront:CreateInvalidation"]
      Resource = [aws_cloudfront_distribution.videos.arn]
    }]
  }
}

resource "aws_iam_role" "service_pod" {
  for_each = local.pod_role_statements

  name = "wildframe-${var.environment}-pod-${each.key}"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "pods.eks.amazonaws.com" }
      Action    = ["sts:AssumeRole", "sts:TagSession"]
    }]
  })
}

resource "aws_iam_role_policy" "service_pod" {
  for_each = local.pod_role_statements

  name = "service-access"
  role = aws_iam_role.service_pod[each.key].id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = each.value
  })
}

resource "aws_eks_pod_identity_association" "service" {
  for_each = local.pod_role_statements

  cluster_name    = aws_eks_cluster.main.name
  namespace       = "wildframe-${var.environment}"
  service_account = each.key
  role_arn        = aws_iam_role.service_pod[each.key].arn
}

# EKS add-ons and pod roles, planned with mocked providers: no credentials, no
# AWS account and nothing applied.

mock_provider "aws" {}
mock_provider "aws" {
  alias = "dr"
}
mock_provider "kubernetes" {}
mock_provider "helm" {}
mock_provider "random" {}
mock_provider "tls" {}

variables {
  environment                    = "staging"
  domain_name                    = "example.com"
  eks_public_access_cidrs        = ["0.0.0.0/0"]
  cloudfront_acm_certificate_arn = ""
}

run "cluster_enforces_policies_and_gives_pods_roles" {
  command = plan

  assert {
    condition     = jsondecode(aws_eks_addon.vpc_cni.configuration_values).enableNetworkPolicy == "true"
    error_message = "The VPC CNI must enforce NetworkPolicy."
  }
  assert {
    condition     = aws_eks_addon.vpc_cni.addon_version == "v1.23.2-eksbuild.12"
    error_message = "The VPC CNI version is pinned for the default Kubernetes version."
  }
  assert {
    condition     = aws_eks_cluster.main.version == "1.36" && aws_eks_node_group.general.ami_type == "AL2023_x86_64_STANDARD"
    error_message = "Cluster and nodes default to 1.36 on Amazon Linux 2023."
  }
  assert {
    condition     = aws_eks_addon.pod_identity.addon_name == "eks-pod-identity-agent"
    error_message = "The Pod Identity agent must be installed."
  }
  assert {
    condition = { for k, a in aws_eks_pod_identity_association.service : k => "${a.namespace}/${a.service_account}" } == {
      "media-pipeline"  = "wildframe-staging/media-pipeline"
      "uploads-service" = "wildframe-staging/uploads-service"
    }
    error_message = "Exactly the two services that call AWS get a role, in the chart's namespace."
  }
  assert {
    condition = alltrue([for r in aws_iam_role.service_pod :
      jsondecode(r.assume_role_policy).Statement[0].Principal.Service == "pods.eks.amazonaws.com" &&
    jsondecode(r.assume_role_policy).Statement[0].Action == ["sts:AssumeRole", "sts:TagSession"]])
    error_message = "Only EKS Pod Identity may assume the pod roles."
  }
  assert {
    condition = [for s in local.pod_role_statements["uploads-service"] : "${join(",", s.Action)} ${join(",", s.Resource)}"] == [
      "s3:PutObject,s3:GetObject,s3:DeleteObject,s3:AbortMultipartUpload,s3:ListMultipartUploadParts arn:aws:s3:::wildframe-uploads/*",
      "s3:ListBucket arn:aws:s3:::wildframe-uploads",
    ]
    error_message = "uploads-service gets exactly these S3 permissions."
  }
}

run "a_kubernetes_version_without_a_pinned_cni_is_refused" {
  command = plan

  variables {
    vpc_cni_addon_versions = {}
  }

  expect_failures = [aws_eks_addon.vpc_cni]
}

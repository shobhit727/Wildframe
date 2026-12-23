# Internet entry point for the API: an Application Load Balancer created by the
# AWS Load Balancer Controller from the chart's Ingress (docs/adr/0002, #1375).
#
# Terraform owns everything that holds an account ID or a security setting, and
# passes it to the controller as IngressClassParams. Those override annotations,
# so no Ingress in the cluster can weaken the TLS policy or drop the WAF.
#
# Two steps, because the EKS API is private: apply once, validate the
# certificate in DNS, then set alb_controller_enabled = true and apply again from
# inside the VPC. See docs/runbooks/alb-ingress.md.

locals {
  ingress_hostname = var.ingress_hostname != "" ? var.ingress_hostname : (
    var.environment == "production" ? "app.${var.domain_name}" : "${var.environment}.${var.domain_name}"
  )

  alb_controller_namespace       = "kube-system"
  alb_controller_service_account = "aws-load-balancer-controller"
  alb_arn_prefix                 = "arn:aws:elasticloadbalancing:${var.aws_region}:${data.aws_caller_identity.current.account_id}"
  ec2_arn_prefix                 = "arn:aws:ec2:${var.aws_region}:${data.aws_caller_identity.current.account_id}"
  eks_oidc_issuer                = replace(aws_eks_cluster.main.identity[0].oidc[0].issuer, "https://", "")
}

# --- Controller identity (IRSA) ------------------------------------------------

resource "aws_iam_openid_connect_provider" "eks" {
  url            = aws_eks_cluster.main.identity[0].oidc[0].issuer
  client_id_list = ["sts.amazonaws.com"]
}

resource "aws_iam_role" "alb_controller" {
  name = "wildframe-${var.environment}-alb-controller"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Federated = aws_iam_openid_connect_provider.eks.arn }
      Action    = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = {
          "${local.eks_oidc_issuer}:aud" = "sts.amazonaws.com"
          "${local.eks_oidc_issuer}:sub" = "system:serviceaccount:${local.alb_controller_namespace}:${local.alb_controller_service_account}"
        }
      }
    }]
  })
}

# Upstream's v3.8.0 policy cut down to what this stack uses: ALBs only (no NLB,
# Cognito, Shield, WAF Classic, IPAM or Outposts), and writes only to resources
# tagged for this cluster or, where AWS offers no tag condition, to this
# account's application load balancers. Compare again when upgrading:
# https://raw.githubusercontent.com/kubernetes-sigs/aws-load-balancer-controller/v3.8.0/docs/install/iam_policy.json
resource "aws_iam_role_policy" "alb_controller" {
  name = "manage-cluster-albs"
  role = aws_iam_role.alb_controller.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "ServiceLinkedRole"
        Effect    = "Allow"
        Action    = "iam:CreateServiceLinkedRole"
        Resource  = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:role/aws-service-role/elasticloadbalancing.amazonaws.com/*"
        Condition = { StringEquals = { "iam:AWSServiceName" = "elasticloadbalancing.amazonaws.com" } }
      },
      {
        # Read-only.
        Sid    = "Read"
        Effect = "Allow"
        Action = [
          "acm:ListCertificates",
          "ec2:DescribeAccountAttributes",
          "ec2:DescribeAddresses",
          "ec2:DescribeAvailabilityZones",
          "ec2:DescribeInstances",
          "ec2:DescribeInternetGateways",
          "ec2:DescribeNetworkInterfaces",
          "ec2:DescribeRouteTables",
          "ec2:DescribeSecurityGroups",
          "ec2:DescribeSubnets",
          "ec2:DescribeTags",
          "ec2:DescribeVpcPeeringConnections",
          "ec2:DescribeVpcs",
          "ec2:ValidateSecurityGroupQuotasForInterface",
          "elasticloadbalancing:DescribeCapacityReservation",
          "elasticloadbalancing:DescribeListenerAttributes",
          "elasticloadbalancing:DescribeListenerCertificates",
          "elasticloadbalancing:DescribeListeners",
          "elasticloadbalancing:DescribeLoadBalancerAttributes",
          "elasticloadbalancing:DescribeLoadBalancers",
          "elasticloadbalancing:DescribeRules",
          "elasticloadbalancing:DescribeSSLPolicies",
          "elasticloadbalancing:DescribeTags",
          "elasticloadbalancing:DescribeTargetGroupAttributes",
          "elasticloadbalancing:DescribeTargetGroups",
          "elasticloadbalancing:DescribeTargetHealth",
          "elasticloadbalancing:DescribeTrustStores",
        ]
        Resource = "*"
      },
      {
        Sid      = "ReadCertificates"
        Effect   = "Allow"
        Action   = "acm:DescribeCertificate"
        Resource = "arn:aws:acm:${var.aws_region}:${data.aws_caller_identity.current.account_id}:certificate/*"
      },
      {
        Sid      = "ReadVpcSecurityGroups"
        Effect   = "Allow"
        Action   = "ec2:GetSecurityGroupsForVpc"
        Resource = aws_vpc.main.arn
      },
      {
        Sid      = "WebAcl"
        Effect   = "Allow"
        Action   = ["wafv2:GetWebACL", "wafv2:GetWebACLForResource", "wafv2:AssociateWebACL", "wafv2:DisassociateWebACL"]
        Resource = [aws_wafv2_web_acl.api.arn, "${local.alb_arn_prefix}:loadbalancer/app/*"]
      },
      {
        # AWS supports no resource restriction on this action.
        Sid      = "AttachWebAclToAlb"
        Effect   = "Allow"
        Action   = "elasticloadbalancing:SetWebAcl"
        Resource = "*"
      },
      {
        Sid      = "CreateSecurityGroup"
        Effect   = "Allow"
        Action   = "ec2:CreateSecurityGroup"
        Resource = [aws_vpc.main.arn, "${local.ec2_arn_prefix}:security-group/*"]
      },
      {
        Sid      = "TagNewSecurityGroup"
        Effect   = "Allow"
        Action   = "ec2:CreateTags"
        Resource = "${local.ec2_arn_prefix}:security-group/*"
        Condition = {
          StringEquals = {
            "ec2:CreateAction"                     = "CreateSecurityGroup"
            "aws:RequestTag/elbv2.k8s.aws/cluster" = aws_eks_cluster.main.name
          }
        }
      },
      {
        Sid      = "RetagOwnSecurityGroup"
        Effect   = "Allow"
        Action   = ["ec2:CreateTags", "ec2:DeleteTags"]
        Resource = "${local.ec2_arn_prefix}:security-group/*"
        Condition = {
          Null         = { "aws:RequestTag/elbv2.k8s.aws/cluster" = "true" }
          StringEquals = { "aws:ResourceTag/elbv2.k8s.aws/cluster" = aws_eks_cluster.main.name }
        }
      },
      {
        Sid       = "ManageOwnSecurityGroups"
        Effect    = "Allow"
        Action    = ["ec2:AuthorizeSecurityGroupIngress", "ec2:RevokeSecurityGroupIngress", "ec2:DeleteSecurityGroup"]
        Resource  = "${local.ec2_arn_prefix}:security-group/*"
        Condition = { StringEquals = { "aws:ResourceTag/elbv2.k8s.aws/cluster" = aws_eks_cluster.main.name } }
      },
      {
        # The rule that lets the ALB reach the pods sits on the group EKS created
        # and tagged for the nodes.
        Sid       = "OpenNodesToAlb"
        Effect    = "Allow"
        Action    = ["ec2:AuthorizeSecurityGroupIngress", "ec2:RevokeSecurityGroupIngress"]
        Resource  = "${local.ec2_arn_prefix}:security-group/*"
        Condition = { StringEquals = { "aws:ResourceTag/kubernetes.io/cluster/${aws_eks_cluster.main.name}" = "owned" } }
      },
      {
        Sid       = "CreateTaggedLoadBalancer"
        Effect    = "Allow"
        Action    = ["elasticloadbalancing:CreateLoadBalancer", "elasticloadbalancing:CreateTargetGroup"]
        Resource  = ["${local.alb_arn_prefix}:loadbalancer/app/*", "${local.alb_arn_prefix}:targetgroup/*"]
        Condition = { StringEquals = { "aws:RequestTag/elbv2.k8s.aws/cluster" = aws_eks_cluster.main.name } }
      },
      {
        Sid      = "TagNewLoadBalancer"
        Effect   = "Allow"
        Action   = "elasticloadbalancing:AddTags"
        Resource = ["${local.alb_arn_prefix}:loadbalancer/app/*", "${local.alb_arn_prefix}:targetgroup/*"]
        Condition = {
          StringEquals = {
            "elasticloadbalancing:CreateAction"    = ["CreateLoadBalancer", "CreateTargetGroup"]
            "aws:RequestTag/elbv2.k8s.aws/cluster" = aws_eks_cluster.main.name
          }
        }
      },
      {
        Sid      = "RetagOwnLoadBalancer"
        Effect   = "Allow"
        Action   = ["elasticloadbalancing:AddTags", "elasticloadbalancing:RemoveTags"]
        Resource = ["${local.alb_arn_prefix}:loadbalancer/app/*", "${local.alb_arn_prefix}:targetgroup/*"]
        Condition = {
          Null         = { "aws:RequestTag/elbv2.k8s.aws/cluster" = "true" }
          StringEquals = { "aws:ResourceTag/elbv2.k8s.aws/cluster" = aws_eks_cluster.main.name }
        }
      },
      {
        Sid    = "ManageOwnLoadBalancer"
        Effect = "Allow"
        Action = [
          "elasticloadbalancing:DeleteLoadBalancer",
          "elasticloadbalancing:DeleteTargetGroup",
          "elasticloadbalancing:ModifyCapacityReservation",
          "elasticloadbalancing:ModifyLoadBalancerAttributes",
          "elasticloadbalancing:ModifyTargetGroup",
          "elasticloadbalancing:ModifyTargetGroupAttributes",
          "elasticloadbalancing:SetIpAddressType",
          "elasticloadbalancing:SetSecurityGroups",
          "elasticloadbalancing:SetSubnets",
        ]
        Resource  = ["${local.alb_arn_prefix}:loadbalancer/app/*", "${local.alb_arn_prefix}:targetgroup/*"]
        Condition = { StringEquals = { "aws:ResourceTag/elbv2.k8s.aws/cluster" = aws_eks_cluster.main.name } }
      },
      {
        # Upstream puts no tag condition on listeners, rules and targets.
        Sid    = "ListenersRulesTargets"
        Effect = "Allow"
        Action = [
          "elasticloadbalancing:AddListenerCertificates",
          "elasticloadbalancing:AddTags",
          "elasticloadbalancing:CreateListener",
          "elasticloadbalancing:CreateRule",
          "elasticloadbalancing:DeleteListener",
          "elasticloadbalancing:DeleteRule",
          "elasticloadbalancing:ModifyListener",
          "elasticloadbalancing:ModifyListenerAttributes",
          "elasticloadbalancing:ModifyRule",
          "elasticloadbalancing:RemoveListenerCertificates",
          "elasticloadbalancing:RemoveTags",
          "elasticloadbalancing:SetRulePriorities",
        ]
        Resource = ["${local.alb_arn_prefix}:listener/app/*", "${local.alb_arn_prefix}:listener-rule/app/*"]
      },
      {
        Sid       = "CreateListenerOnOwnLoadBalancer"
        Effect    = "Allow"
        Action    = "elasticloadbalancing:CreateListener"
        Resource  = "${local.alb_arn_prefix}:loadbalancer/app/*"
        Condition = { StringEquals = { "aws:ResourceTag/elbv2.k8s.aws/cluster" = aws_eks_cluster.main.name } }
      },
      {
        Sid       = "RegisterTargets"
        Effect    = "Allow"
        Action    = ["elasticloadbalancing:RegisterTargets", "elasticloadbalancing:DeregisterTargets"]
        Resource  = "${local.alb_arn_prefix}:targetgroup/*"
        Condition = { StringEquals = { "aws:ResourceTag/elbv2.k8s.aws/cluster" = aws_eks_cluster.main.name } }
      },
    ]
  })
}

# --- Load balancer logs --------------------------------------------------------

# Access logs and connection logs. Connection logs record the negotiated key
# exchange, which is how post-quantum coverage is measured. AWS can deliver
# these logs only to a bucket encrypted with SSE-S3, not SSE-KMS.
resource "aws_s3_bucket" "alb_logs" {
  bucket = "wildframe-alb-logs-${var.environment}-${data.aws_caller_identity.current.account_id}"

  tags = {
    Name = "wildframe-alb-logs-${var.environment}"
  }
}

resource "aws_s3_bucket_versioning" "alb_logs" {
  bucket = aws_s3_bucket.alb_logs.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_public_access_block" "alb_logs" {
  bucket = aws_s3_bucket.alb_logs.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "alb_logs" {
  bucket = aws_s3_bucket.alb_logs.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "alb_logs" {
  bucket = aws_s3_bucket.alb_logs.id

  rule {
    id     = "expire-alb-logs"
    status = "Enabled"

    filter {}

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }

    expiration {
      days = 365
    }

    noncurrent_version_expiration {
      noncurrent_days = 30
    }
  }
}

resource "aws_s3_bucket_notification" "alb_logs" {
  bucket      = aws_s3_bucket.alb_logs.id
  eventbridge = true
}

resource "aws_s3_bucket_policy" "alb_logs" {
  bucket = aws_s3_bucket.alb_logs.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = [aws_s3_bucket.alb_logs.arn, "${aws_s3_bucket.alb_logs.arn}/*"]
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      },
      {
        Sid       = "AllowLoadBalancerLogs"
        Effect    = "Allow"
        Principal = { Service = "logdelivery.elasticloadbalancing.amazonaws.com" }
        Action    = "s3:PutObject"
        Resource = [
          "${aws_s3_bucket.alb_logs.arn}/access/AWSLogs/${data.aws_caller_identity.current.account_id}/*",
          "${aws_s3_bucket.alb_logs.arn}/connection/AWSLogs/${data.aws_caller_identity.current.account_id}/*",
        ]
      },
      {
        Sid       = "AllowS3ServerAccessLogs"
        Effect    = "Allow"
        Principal = { Service = "logging.s3.amazonaws.com" }
        Action    = "s3:PutObject"
        Resource  = "${aws_s3_bucket.alb_logs.arn}/self/*"
        Condition = {
          StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.current.account_id }
        }
      },
    ]
  })

  depends_on = [aws_s3_bucket_public_access_block.alb_logs]
}

resource "aws_s3_bucket_logging" "alb_logs" {
  bucket        = aws_s3_bucket.alb_logs.id
  target_bucket = aws_s3_bucket.alb_logs.id
  target_prefix = "self/"
}

# --- WAF -----------------------------------------------------------------------

# The videos web ACL has CLOUDFRONT scope and cannot be attached to an ALB.
resource "aws_wafv2_web_acl" "api" {
  name  = "wildframe-${var.environment}-api-waf"
  scope = "REGIONAL"

  default_action {
    allow {}
  }

  rule {
    name     = "AWSManagedRulesCommonRuleSet"
    priority = 1

    override_action {
      none {}
    }

    statement {
      managed_rule_group_statement {
        vendor_name = "AWS"
        name        = "AWSManagedRulesCommonRuleSet"

        # This rule blocks bodies over 8 KB, and the API takes up to 5 MiB. The
        # gateway enforces the real limit (MAX_REQUEST_BODY_SIZE).
        rule_action_override {
          name = "SizeRestrictions_BODY"
          action_to_use {
            count {}
          }
        }
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "wildframe-api-common-rules"
      sampled_requests_enabled   = true
    }
  }

  rule {
    name     = "AWSManagedRulesKnownBadInputsRuleSet"
    priority = 2

    override_action {
      none {}
    }

    statement {
      managed_rule_group_statement {
        vendor_name = "AWS"
        name        = "AWSManagedRulesKnownBadInputsRuleSet"
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "wildframe-api-known-bad-inputs"
      sampled_requests_enabled   = true
    }
  }

  # Counts the connecting address. Behind Cloudflare that is Cloudflare's, so
  # switch to a forwarded_ip_config when it goes in front.
  rule {
    name     = "RateLimitPerIP"
    priority = 10

    action {
      block {}
    }

    statement {
      rate_based_statement {
        limit              = 10000
        aggregate_key_type = "IP"
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "wildframe-api-rate-limit"
      sampled_requests_enabled   = true
    }
  }

  visibility_config {
    cloudwatch_metrics_enabled = true
    metric_name                = "wildframe-api-waf"
    sampled_requests_enabled   = true
  }

  tags = {
    Name = "wildframe-${var.environment}-api-waf"
  }
}

resource "aws_kms_key" "api_waf_logs" {
  description             = "KMS key for the API web ACL log group"
  deletion_window_in_days = 30
  enable_key_rotation     = true
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "EnableRootAccountPermissions"
        Effect    = "Allow"
        Principal = { AWS = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:root" }
        Action    = "kms:*"
        Resource  = "*"
      },
      {
        Sid       = "AllowCloudWatchLogs"
        Effect    = "Allow"
        Principal = { Service = "logs.${var.aws_region}.amazonaws.com" }
        Action    = ["kms:Encrypt*", "kms:Decrypt*", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:Describe*"]
        Resource  = "*"
        Condition = {
          ArnEquals = {
            "kms:EncryptionContext:aws:logs:arn" = "arn:aws:logs:${var.aws_region}:${data.aws_caller_identity.current.account_id}:log-group:aws-waf-logs-wildframe-${var.environment}-api"
          }
        }
      },
    ]
  })

  tags = {
    Name = "wildframe-${var.environment}-api-waf-logs"
  }
}

resource "aws_cloudwatch_log_group" "api_waf" {
  # WAF requires the aws-waf-logs- prefix.
  name              = "aws-waf-logs-wildframe-${var.environment}-api"
  retention_in_days = 365
  kms_key_id        = aws_kms_key.api_waf_logs.arn

  tags = {
    Name = "wildframe-${var.environment}-api-waf-logs"
  }
}

resource "aws_cloudwatch_log_resource_policy" "api_waf" {
  policy_name = "wildframe-${var.environment}-api-waf-logs"
  policy_document = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "AllowWAFLogDelivery"
      Effect    = "Allow"
      Principal = { Service = "delivery.logs.amazonaws.com" }
      Action    = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource  = "${aws_cloudwatch_log_group.api_waf.arn}:*"
      Condition = {
        StringEquals = { "aws:SourceAccount" = data.aws_caller_identity.current.account_id }
      }
    }]
  })
}

resource "aws_wafv2_web_acl_logging_configuration" "api" {
  resource_arn            = aws_wafv2_web_acl.api.arn
  log_destination_configs = [aws_cloudwatch_log_group.api_waf.arn]

  redacted_fields {
    single_header {
      name = "authorization"
    }
  }

  redacted_fields {
    single_header {
      name = "cookie"
    }
  }

  depends_on = [aws_cloudwatch_log_resource_policy.api_waf]
}

# --- Controller ------------------------------------------------------------------

# Waits until the certificate is issued, which needs the DNS record from the
# api_certificate_validation_records output.
resource "aws_acm_certificate_validation" "api" {
  count = var.alb_controller_enabled ? 1 : 0

  certificate_arn = aws_acm_certificate.api.arn
}

# AWS patches the load balancer; this controller we must upgrade ourselves.
resource "helm_release" "alb_controller" {
  count = var.alb_controller_enabled ? 1 : 0

  name       = "aws-load-balancer-controller"
  repository = "https://aws.github.io/eks-charts"
  chart      = "aws-load-balancer-controller"
  version    = "3.8.0"
  namespace  = local.alb_controller_namespace
  atomic     = true

  values = [yamlencode({
    clusterName = aws_eks_cluster.main.name
    # Pods cannot reach instance metadata, so both must be given.
    region = var.aws_region
    vpcId  = aws_vpc.main.id

    serviceAccount = {
      name        = local.alb_controller_service_account
      annotations = { "eks.amazonaws.com/role-arn" = aws_iam_role.alb_controller.arn }
    }

    # Unused features, off so the IAM role does not need their permissions.
    enableShield                = false
    enableWaf                   = false
    enableServiceMutatorWebhook = false

    ingressClassParams = {
      spec = {
        scheme          = "internet-facing"
        targetType      = "ip"
        certificateArn  = [aws_acm_certificate_validation.api[0].certificate_arn]
        sslPolicy       = var.alb_ssl_policy
        sslRedirectPort = "443"
        inboundCIDRs    = var.ingress_allowed_cidrs
        wafv2AclArn     = aws_wafv2_web_acl.api.arn
        subnets         = { ids = aws_subnet.public[*].id }
        loadBalancerAttributes = [
          { key = "access_logs.s3.enabled", value = "true" },
          { key = "access_logs.s3.bucket", value = aws_s3_bucket.alb_logs.id },
          { key = "access_logs.s3.prefix", value = "access" },
          { key = "connection_logs.s3.enabled", value = "true" },
          { key = "connection_logs.s3.bucket", value = aws_s3_bucket.alb_logs.id },
          { key = "connection_logs.s3.prefix", value = "connection" },
          { key = "deletion_protection.enabled", value = tostring(var.environment != "development") },
          # Above the gateway's 30 s upstream timeout, below its 75 s keep-alive
          # (docs/TIMEOUT_ORDERING.md).
          { key = "idle_timeout.timeout_seconds", value = "60" },
          { key = "routing.http.drop_invalid_header_fields.enabled", value = "true" },
          # The gateway trusts the last X-Forwarded-For entry only because the
          # ALB appends the address it saw.
          { key = "routing.http.xff_header_processing.mode", value = "append" },
        ]
      }
    }
  })]

  depends_on = [
    aws_eks_node_group.general,
    aws_iam_role_policy.alb_controller,
    aws_s3_bucket_policy.alb_logs,
    aws_s3_bucket_server_side_encryption_configuration.alb_logs,
  ]
}

# --- Outputs ---------------------------------------------------------------------

output "api_certificate_validation_records" {
  description = "DNS records to create so ACM issues the certificate for the ingress host"
  value = [for o in aws_acm_certificate.api.domain_validation_options : {
    name  = o.resource_record_name
    type  = o.resource_record_type
    value = o.resource_record_value
  }]
}

output "ingress_hostname" {
  description = "Host the certificate covers; must equal ingress.host in the Helm values"
  value       = local.ingress_hostname
}

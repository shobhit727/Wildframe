# Country gate at the edge. The countries are the owner's list, shared with the
# Helm chart, so it is changed in one place.
locals {
  country_gate      = yamldecode(file("${path.module}/../helm/wildframe/allowed-countries.yaml"))
  allowed_countries = flatten([for region in local.country_gate.open_regions : local.country_gate.regions[region]])

  blocked_countries = local.country_gate.blocked_countries
  # Open to an existing user from a closed country. The gateway reads the same file.
  account_routes = jsondecode(file("${path.module}/../../services/api-gateway/app/account_routes.json"))

  # Answered from any country: probes and Stripe's webhook. Exact paths only.
  country_exempt_paths = [
    "/health",
    "/ready",
    "/gateway/health",
    "/gateway/ready",
    "/billing/api/v1/billing/webhooks/stripe",
  ]
}

variable "api_alb_arn" {
  description = "ARN of the API load balancer (created by the AWS Load Balancer Controller). Empty creates the web ACL without attaching it."
  type        = string
  default     = ""
}

variable "web_app_origin" {
  description = "Origin of the web app, e.g. https://app.example.com, so it can read a refusal from the load balancer. Empty sends no CORS headers."
  type        = string
  default     = ""
}

# An ALB adds no country header by itself. This web ACL blocks by default and has
# one Allow rule per open country, which inserts x-amzn-waf-viewer-country. WAF
# overwrites a header of the same name, and rule 1 blocks any client that sends
# an x-amzn-waf- header at all.
# https://docs.aws.amazon.com/waf/latest/developerguide/customizing-the-incoming-request.html
resource "aws_wafv2_web_acl" "api" {
  name  = "wildframe-${var.environment}-api-country"
  scope = "REGIONAL"

  custom_response_body {
    key          = "country_not_available"
    content_type = "APPLICATION_JSON"
    content      = jsonencode({ detail = { error = "country_not_available" } })
  }

  default_action {
    block {
      custom_response {
        response_code            = 451
        custom_response_body_key = "country_not_available"

        dynamic "response_header" {
          for_each = var.web_app_origin == "" ? {} : {
            "access-control-allow-origin"      = var.web_app_origin
            "access-control-allow-credentials" = "true"
          }
          content {
            name  = response_header.key
            value = response_header.value
          }
        }
      }
    }
  }

  rule {
    name     = "known-bad-inputs"
    priority = 0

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
      metric_name                = "wildframe-api-bad-inputs"
      sampled_requests_enabled   = true
    }
  }

  rule {
    name     = "block-forged-waf-headers"
    priority = 1

    action {
      block {}
    }

    statement {
      byte_match_statement {
        search_string         = "x-amzn-waf-"
        positional_constraint = "STARTS_WITH"

        field_to_match {
          headers {
            match_pattern {
              all {}
            }
            match_scope       = "KEY"
            oversize_handling = "MATCH"
          }
        }

        text_transformation {
          priority = 0
          type     = "LOWERCASE"
        }
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "wildframe-forged-waf-header"
      sampled_requests_enabled   = true
    }
  }

  rule {
    name     = "allow-exempt-paths"
    priority = 2

    action {
      allow {}
    }

    statement {
      or_statement {
        dynamic "statement" {
          for_each = local.country_exempt_paths
          content {
            byte_match_statement {
              search_string         = statement.value
              positional_constraint = "EXACTLY"

              field_to_match {
                uri_path {}
              }

              text_transformation {
                priority = 0
                type     = "NONE"
              }
            }
          }
        }
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "wildframe-country-exempt"
      sampled_requests_enabled   = true
    }
  }

  # Refused on every route below this one, account management included.
  dynamic "rule" {
    for_each = length(local.blocked_countries) == 0 ? [] : [1]
    content {
      name     = "block-sanctioned-countries"
      priority = 3

      action {
        block {
          custom_response {
            response_code            = 451
            custom_response_body_key = "country_not_available"
          }
        }
      }

      statement {
        geo_match_statement {
          country_codes = local.blocked_countries
        }
      }

      visibility_config {
        cloudwatch_metrics_enabled = true
        metric_name                = "wildframe-country-blocked"
        sampled_requests_enabled   = true
      }
    }
  }

  # CORS preflights carry no data and must succeed for the browser to read a 451.
  rule {
    name     = "allow-preflight"
    priority = 4

    action {
      allow {}
    }

    statement {
      byte_match_statement {
        search_string         = "OPTIONS"
        positional_constraint = "EXACTLY"

        field_to_match {
          method {}
        }

        text_transformation {
          priority = 0
          type     = "NONE"
        }
      }
    }

    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "wildframe-preflight"
      sampled_requests_enabled   = true
    }
  }

  dynamic "rule" {
    for_each = local.allowed_countries
    content {
      name     = "allow-${rule.value}"
      priority = 10 + rule.key

      action {
        allow {
          custom_request_handling {
            insert_header {
              name  = "viewer-country"
              value = rule.value
            }
          }
        }
      }

      statement {
        geo_match_statement {
          country_codes = [rule.value]
        }
      }

      visibility_config {
        cloudwatch_metrics_enabled = true
        metric_name                = "wildframe-country-${rule.value}"
        sampled_requests_enabled   = true
      }
    }
  }

  # Reached by closed and unknown countries (open ones matched above). No
  # country header is inserted: the gateway allows these routes without one.
  dynamic "rule" {
    for_each = local.account_routes
    content {
      name     = "allow-account-${rule.key}"
      priority = 100 + rule.key

      action {
        allow {}
      }

      statement {
        and_statement {
          statement {
            byte_match_statement {
              search_string         = rule.value.method
              positional_constraint = "EXACTLY"

              field_to_match {
                method {}
              }

              text_transformation {
                priority = 0
                type     = "NONE"
              }
            }
          }
          statement {
            regex_match_statement {
              regex_string = rule.value.path

              field_to_match {
                uri_path {}
              }

              text_transformation {
                priority = 0
                type     = "NONE"
              }
            }
          }
        }
      }

      visibility_config {
        cloudwatch_metrics_enabled = true
        metric_name                = "wildframe-account-${rule.key}"
        sampled_requests_enabled   = true
      }
    }
  }

  visibility_config {
    cloudwatch_metrics_enabled = true
    metric_name                = "wildframe-api-country"
    sampled_requests_enabled   = true
  }
}

resource "aws_wafv2_web_acl_logging_configuration" "api" {
  resource_arn            = aws_wafv2_web_acl.api.arn
  log_destination_configs = [aws_cloudwatch_log_group.waf.arn]

  dynamic "redacted_fields" {
    for_each = ["authorization", "cookie"]
    content {
      single_header {
        name = redacted_fields.value
      }
    }
  }

  depends_on = [aws_cloudwatch_log_resource_policy.waf]
}

resource "aws_wafv2_web_acl_association" "api" {
  count        = var.api_alb_arn == "" ? 0 : 1
  resource_arn = var.api_alb_arn
  web_acl_arn  = aws_wafv2_web_acl.api.arn
}

output "api_country_web_acl_arn" {
  description = "Web ACL to attach to the API load balancer."
  value       = aws_wafv2_web_acl.api.arn
}

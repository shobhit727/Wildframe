"""The edge, CloudFront and the gateway must use one country list."""

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TF = REPO / "infrastructure/terraform"
CHART = REPO / "infrastructure/helm/wildframe"
LIST = "allowed-countries.yaml"


def test_terraform_and_chart_read_the_same_file():
    country_tf = (TF / "country.tf").read_text()
    assert f"helm/wildframe/{LIST}" in country_tf
    assert LIST in (CHART / "templates/deployment.yaml").read_text()


def test_cloudfront_serves_only_the_listed_countries():
    main_tf = (TF / "main.tf").read_text()
    assert 'restriction_type = "whitelist"' in main_tf
    assert "setsubtract(local.allowed_countries, local.blocked_countries)" in main_tf
    assert 'restriction_type = "none"' not in main_tf


def test_load_balancer_acl_blocks_by_default_and_refuses_forged_headers():
    acl = (TF / "country.tf").read_text()
    default = acl.split("default_action {", 1)[1].split("rule {", 1)[0]
    assert "block {" in default and "response_code            = 451" in default
    assert 'search_string         = "x-amzn-waf-"' in acl
    assert 'name  = "viewer-country"' in acl
    stripe = "/billing/api/v1/billing/webhooks/stripe"
    assert stripe in acl
    assert stripe in (REPO / "services/api-gateway/app/middleware.py").read_text()


def test_every_service_that_needs_the_licence_switch_and_the_list_gets_them():
    deployment = (CHART / "templates/deployment.yaml").read_text()
    assert '(list "billing-service" "content-service" "search-service")' in deployment
    assert '(list "api-gateway" "content-service" "streaming-service")' in deployment

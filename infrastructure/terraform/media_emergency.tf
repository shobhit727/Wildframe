# The function behind the owner's emergency role: scripts/key_emergency.py, run
# with `--invoke`. Callers choose among four commands; they cannot change the
# code or its permissions. Exists only when owner_principal_arns is set.

data "archive_file" "media_emergency" {
  type        = "zip"
  source_file = "${path.module}/../../scripts/key_emergency.py"
  output_path = "${path.module}/.terraform/key_emergency.zip"
}

resource "aws_cloudwatch_log_group" "media_emergency" {
  count    = length(var.owner_principal_arns) > 0 ? 1 : 0
  provider = aws.media

  name              = "/aws/lambda/wildframe-${var.environment}-key-emergency"
  retention_in_days = 365
  kms_key_id        = aws_kms_key.audit.arn
}

resource "aws_iam_role" "media_emergency" {
  count    = length(var.owner_principal_arns) > 0 ? 1 : 0
  provider = aws.media

  name = "wildframe-${var.environment}-key-emergency-function"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "media_emergency" {
  count    = length(var.owner_principal_arns) > 0 ? 1 : 0
  provider = aws.media

  name   = "key-emergency"
  role   = aws_iam_role.media_emergency[0].id
  policy = module.media_policies.identity_policies.function
}

resource "aws_iam_role_policy" "media_emergency_logs" {
  count    = length(var.owner_principal_arns) > 0 ? 1 : 0
  provider = aws.media

  name = "logs"
  role = aws_iam_role.media_emergency[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.media_emergency[0].arn}:*"
      },
      {
        # X-Ray takes no resource restriction.
        Effect   = "Allow"
        Action   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords"]
        Resource = "*"
      },
    ]
  })
}

resource "aws_lambda_function" "media_emergency" {
  # checkov:skip=CKV_AWS_115:A reservation fails to apply in an account with a low concurrency quota, and calls are rare and by hand.
  # checkov:skip=CKV_AWS_116:Called synchronously; the caller gets the error.
  # checkov:skip=CKV_AWS_117:It calls KMS, S3 bucket policy and IAM APIs; inside the VPC an emergency would depend on the cluster network.
  # checkov:skip=CKV_AWS_272:The code is one file from this repository, applied by Terraform; code signing is a follow-up.
  count    = length(var.owner_principal_arns) > 0 ? 1 : 0
  provider = aws.media

  function_name    = "wildframe-${var.environment}-key-emergency"
  role             = aws_iam_role.media_emergency[0].arn
  runtime          = "python3.12"
  handler          = "key_emergency.lambda_handler"
  filename         = data.archive_file.media_emergency.output_path
  source_code_hash = data.archive_file.media_emergency.output_base64sha256
  timeout          = 120
  memory_size      = 256

  tracing_config {
    mode = "Active"
  }

  depends_on = [
    aws_cloudwatch_log_group.media_emergency,
    aws_iam_role_policy.media_emergency,
    aws_iam_role_policy.media_emergency_logs,
  ]
}

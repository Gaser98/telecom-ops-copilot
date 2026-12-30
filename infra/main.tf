resource "random_id" "suffix" {
  byte_length = 4
}

locals {
  name_prefix = "${var.project_name}-${random_id.suffix.hex}"
}

# ------------------------------------------------------------------
# S3 Bucket: raw call traces (traces/), IVR XML apps (ivr-apps/),
# processed incidents (processed/), and generated call flows (flows/)
# ------------------------------------------------------------------
resource "aws_s3_bucket" "artifacts" {
  bucket        = "${local.name_prefix}-artifacts"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "artifacts" {
  bucket                  = aws_s3_bucket.artifacts.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

# ------------------------------------------------------------------
# DynamoDB Tables (PAY_PER_REQUEST — zero idle cost)
# ------------------------------------------------------------------
resource "aws_dynamodb_table" "incidents" {
  name         = "${local.name_prefix}-incidents"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "ivr_service"
  range_key    = "call_timestamp_id"

  attribute {
    name = "ivr_service"
    type = "S"
  }

  attribute {
    name = "call_timestamp_id"
    type = "S"
  }

  attribute {
    name = "root_cause_category"
    type = "S"
  }

  global_secondary_index {
    name            = "by-root-cause"
    hash_key        = "root_cause_category"
    range_key       = "call_timestamp_id"
    projection_type = "ALL"
  }
}

resource "aws_dynamodb_table" "flows" {
  name         = "${local.name_prefix}-flows"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "app_id"

  attribute {
    name = "app_id"
    type = "S"
  }
}

# ------------------------------------------------------------------
# Lambda Deployment Package (pure Python stdlib + runtime boto3)
# ------------------------------------------------------------------
data "archive_file" "lambda_bundle" {
  type        = "zip"
  source_dir  = "${path.module}/../src"
  output_path = "${path.module}/builds/lambda_bundle.zip"
  excludes    = ["**/__pycache__/**", "**/*.pyc", "cli/**"]
}

# ------------------------------------------------------------------
# IAM Role & Least-Privilege Policy for Lambdas
# ------------------------------------------------------------------
data "aws_iam_policy_document" "lambda_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "lambda_exec" {
  name               = "${local.name_prefix}-lambda-role"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

data "aws_iam_policy_document" "lambda_policy" {
  statement {
    sid = "CloudWatchLogs"
    actions = [
      "logs:CreateLogStream",
      "logs:PutLogEvents",
    ]
    resources = [
      "${aws_cloudwatch_log_group.ingest.arn}:*",
      "${aws_cloudwatch_log_group.flow.arn}:*",
      "${aws_cloudwatch_log_group.query.arn}:*",
    ]
  }

  statement {
    sid = "S3Artifacts"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:ListBucket",
    ]
    resources = [
      aws_s3_bucket.artifacts.arn,
      "${aws_s3_bucket.artifacts.arn}/*",
    ]
  }

  statement {
    sid = "DynamoDBAccess"
    actions = [
      "dynamodb:PutItem",
      "dynamodb:GetItem",
      "dynamodb:Query",
      "dynamodb:Scan",
    ]
    resources = [
      aws_dynamodb_table.incidents.arn,
      "${aws_dynamodb_table.incidents.arn}/index/*",
      aws_dynamodb_table.flows.arn,
    ]
  }

  statement {
    sid = "BedrockConverse"
    actions = [
      "bedrock:InvokeModel",
    ]
    resources = [
      "arn:aws:bedrock:*::foundation-model/*",
      "arn:aws:bedrock:*:*:inference-profile/*",
    ]
  }
}

resource "aws_iam_role_policy" "lambda_policy" {
  name   = "${local.name_prefix}-lambda-policy"
  role   = aws_iam_role.lambda_exec.id
  policy = data.aws_iam_policy_document.lambda_policy.json
}

# ------------------------------------------------------------------
# Explicit CloudWatch Log Groups (managed & destroyed by Terraform)
# ------------------------------------------------------------------
resource "aws_cloudwatch_log_group" "ingest" {
  name              = "/aws/lambda/${local.name_prefix}-ingest"
  retention_in_days = var.log_retention_days
}

resource "aws_cloudwatch_log_group" "flow" {
  name              = "/aws/lambda/${local.name_prefix}-flow"
  retention_in_days = var.log_retention_days
}

resource "aws_cloudwatch_log_group" "query" {
  name              = "/aws/lambda/${local.name_prefix}-query"
  retention_in_days = var.log_retention_days
}

# ------------------------------------------------------------------
# Lambda Functions: ingest, flow, query
# ------------------------------------------------------------------
resource "aws_lambda_function" "ingest" {
  function_name    = "${local.name_prefix}-ingest"
  role             = aws_iam_role.lambda_exec.arn
  handler          = "ingest_lambda.handler.lambda_handler"
  runtime          = "python3.12"
  filename         = data.archive_file.lambda_bundle.output_path
  source_code_hash = data.archive_file.lambda_bundle.output_base64sha256
  timeout          = 30
  memory_size      = 256

  environment {
    variables = {
      INCIDENTS_TABLE_NAME = aws_dynamodb_table.incidents.name
      FLOWS_TABLE_NAME     = aws_dynamodb_table.flows.name
      BEDROCK_MODEL_ID     = var.bedrock_model_id
    }
  }

  depends_on = [aws_cloudwatch_log_group.ingest]
}

resource "aws_lambda_function" "flow" {
  function_name    = "${local.name_prefix}-flow"
  role             = aws_iam_role.lambda_exec.arn
  handler          = "flow_lambda.handler.lambda_handler"
  runtime          = "python3.12"
  filename         = data.archive_file.lambda_bundle.output_path
  source_code_hash = data.archive_file.lambda_bundle.output_base64sha256
  timeout          = 60
  memory_size      = 256

  environment {
    variables = {
      FLOWS_TABLE_NAME = aws_dynamodb_table.flows.name
      BEDROCK_MODEL_ID = var.bedrock_model_id
    }
  }

  depends_on = [aws_cloudwatch_log_group.flow]
}

resource "aws_lambda_function" "query" {
  function_name    = "${local.name_prefix}-query"
  role             = aws_iam_role.lambda_exec.arn
  handler          = "query_lambda.handler.lambda_handler"
  runtime          = "python3.12"
  filename         = data.archive_file.lambda_bundle.output_path
  source_code_hash = data.archive_file.lambda_bundle.output_base64sha256
  timeout          = 30
  memory_size      = 256

  environment {
    variables = {
      INCIDENTS_TABLE_NAME  = aws_dynamodb_table.incidents.name
      FLOWS_TABLE_NAME      = aws_dynamodb_table.flows.name
      ARTIFACTS_BUCKET_NAME = aws_s3_bucket.artifacts.bucket
      BEDROCK_MODEL_ID      = var.bedrock_model_id
    }
  }

  depends_on = [aws_cloudwatch_log_group.query]
}

# ------------------------------------------------------------------
# S3 Event Notifications -> ingest_lambda & flow_lambda
# ------------------------------------------------------------------
resource "aws_lambda_permission" "s3_ingest" {
  statement_id  = "AllowS3InvokeIngest"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.ingest.function_name
  principal     = "s3.amazonaws.com"
  source_arn    = aws_s3_bucket.artifacts.arn
}

resource "aws_lambda_permission" "s3_flow" {
  statement_id  = "AllowS3InvokeFlow"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.flow.function_name
  principal     = "s3.amazonaws.com"
  source_arn    = aws_s3_bucket.artifacts.arn
}

resource "aws_s3_bucket_notification" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id

  lambda_function {
    lambda_function_arn = aws_lambda_function.ingest.arn
    events              = ["s3:ObjectCreated:*"]
    filter_prefix       = "traces/"
    filter_suffix       = ".json"
  }

  lambda_function {
    lambda_function_arn = aws_lambda_function.flow.arn
    events              = ["s3:ObjectCreated:*"]
    filter_prefix       = "ivr-apps/"
    filter_suffix       = "trigger.json"
  }

  depends_on = [
    aws_lambda_permission.s3_ingest,
    aws_lambda_permission.s3_flow,
  ]
}

# ------------------------------------------------------------------
# API Gateway HTTP API (v2) -> query_lambda
# ------------------------------------------------------------------
resource "aws_apigatewayv2_api" "copilot" {
  name          = "${local.name_prefix}-api"
  protocol_type = "HTTP"
}

resource "aws_apigatewayv2_integration" "query" {
  api_id                 = aws_apigatewayv2_api.copilot.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.query.invoke_arn
  payload_format_version = "2.0"
}

resource "aws_apigatewayv2_route" "post_query" {
  api_id    = aws_apigatewayv2_api.copilot.id
  route_key = "POST /query"
  target    = "integrations/${aws_apigatewayv2_integration.query.id}"
}

resource "aws_apigatewayv2_route" "get_stats" {
  api_id    = aws_apigatewayv2_api.copilot.id
  route_key = "GET /stats"
  target    = "integrations/${aws_apigatewayv2_integration.query.id}"
}

resource "aws_apigatewayv2_route" "get_flow" {
  api_id    = aws_apigatewayv2_api.copilot.id
  route_key = "GET /flows/{app_id}"
  target    = "integrations/${aws_apigatewayv2_integration.query.id}"
}

resource "aws_apigatewayv2_stage" "default" {
  api_id      = aws_apigatewayv2_api.copilot.id
  name        = "$default"
  auto_deploy = true
}

resource "aws_lambda_permission" "apigw_query" {
  statement_id  = "AllowAPIGWInvokeQuery"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.query.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.copilot.execution_arn}/*/*"
}

# ------------------------------------------------------------------
# CloudWatch Alarms for Processing Failures
# ------------------------------------------------------------------
resource "aws_cloudwatch_metric_alarm" "ingest_errors" {
  alarm_name          = "${local.name_prefix}-ingest-errors"
  alarm_description   = "Triggers when call-trace ingestion Lambda reports >= 1 error in 5 minutes"
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  dimensions = {
    FunctionName = aws_lambda_function.ingest.function_name
  }
}

resource "aws_cloudwatch_metric_alarm" "flow_errors" {
  alarm_name          = "${local.name_prefix}-flow-errors"
  alarm_description   = "Triggers when IVR XML flow-documentation Lambda reports >= 1 error in 5 minutes"
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"

  dimensions = {
    FunctionName = aws_lambda_function.flow.function_name
  }
}

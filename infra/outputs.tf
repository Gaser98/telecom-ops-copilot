output "artifacts_bucket" {
  description = "S3 bucket for traces, IVR XML apps, processed incidents, and flow docs"
  value       = aws_s3_bucket.artifacts.bucket
}

output "incidents_table" {
  description = "DynamoDB table storing processed call-trace incidents"
  value       = aws_dynamodb_table.incidents.name
}

output "flows_table" {
  description = "DynamoDB table storing parsed IVR flow graphs and node indices"
  value       = aws_dynamodb_table.flows.name
}

output "api_url" {
  description = "Base URL of the deployed HTTP API for ops queries and flow lookup"
  value       = aws_apigatewayv2_api.copilot.api_endpoint
}

output "ingest_lambda_name" {
  value = aws_lambda_function.ingest.function_name
}

output "flow_lambda_name" {
  value = aws_lambda_function.flow.function_name
}

output "query_lambda_name" {
  value = aws_lambda_function.query.function_name
}

output "ingest_error_alarm" {
  value = aws_cloudwatch_metric_alarm.ingest_errors.alarm_name
}

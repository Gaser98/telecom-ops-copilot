variable "aws_region" {
  description = "AWS region for deployment and Bedrock inference"
  type        = string
  default     = "us-east-1"
}

variable "project_name" {
  description = "Project name used for resource prefixes and Project tag"
  type        = string
  default     = "telecom-ops-copilot"
}

variable "owner_tag" {
  description = "Owner tag applied to all resources"
  type        = string
  default     = "gaser-portfolio"
}

variable "bedrock_model_id" {
  description = "Bedrock model or cross-region inference profile ID"
  type        = string
  default     = "us.amazon.nova-lite-v1:0"
}

variable "log_retention_days" {
  description = "CloudWatch log retention in days"
  type        = number
  default     = 7
}

variable "ingest_via_sqs" {
  description = "Buffer trace ingestion through SQS with batched Lambda processing (false = direct S3 -> Lambda)"
  type        = bool
  default     = true
}

terraform {
  required_version = ">= 1.10.0" # S3 native state locking (use_lockfile)

  # Optional remote state. Left empty here so local runs use local state; CI passes
  # bucket/key/region with: terraform init -backend-config=backend.hcl
  # (see infra/backend.hcl.example). No account-specific values live in the repo.
  backend "s3" {}

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.70"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.5"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
}

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      Project   = var.project_name
      Owner     = var.owner_tag
      ManagedBy = "terraform"
    }
  }
}

# Account-wide pieces, applied once: GitHub's OIDC identity provider (so workflows can assume an IAM
# role without stored keys) and a monthly budget alert.

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = { source = "hashicorp/aws", version = ">= 5.80" }
  }
}

provider "aws" {
  region = var.region
  default_tags { tags = { project = "nyc-eat-safe-archive" } }
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "budget_email" {
  type        = string
  description = "Where budget alerts go. Set in terraform.tfvars (gitignored)."
}

variable "monthly_budget_usd" {
  type    = number
  default = 5
}

resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
  # AWS no longer relies on these for GitHub, but older provider versions require the argument.
  thumbprint_list = ["6938fd4d98bab03faadb97b34396831e3780aea1", "1c58a3a8518e8759bf075b76b750d4f2df264fcd"]
}

resource "aws_budgets_budget" "monthly" {
  name         = "nyc-eat-safe-archive-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.monthly_budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.budget_email]
  }
  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.budget_email]
  }
}

output "github_oidc_provider_arn" {
  value = aws_iam_openid_connect_provider.github.arn
}

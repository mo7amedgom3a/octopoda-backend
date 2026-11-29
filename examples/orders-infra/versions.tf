terraform {
  required_version = ">= 1.6"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.36.0"
    }
  }
}

# Credential-free plan: this fixture exists to produce a realistic `plan.json` offline. Nothing here
# is ever applied, and the plan is generated with `-refresh=false`.
provider "aws" {
  region = "me-central-1"

  access_key                  = "test"
  secret_key                  = "test"
  skip_credentials_validation = true
  skip_requesting_account_id  = true
  skip_metadata_api_check     = true
}

variable "environment" {
  type = string
  validation {
    condition     = contains(["staging", "prod"], var.environment)
    error_message = "environment must be staging or prod."
  }
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "github_repo" {
  type    = string
  default = "shortell/nyc-eat-safe-archive"
}

variable "lock_mode" {
  type        = string
  description = "GOVERNANCE (admins can override; for trials) or COMPLIANCE (nobody can delete or shorten, including the root user)."
  validation {
    condition     = contains(["GOVERNANCE", "COMPLIANCE"], var.lock_mode)
    error_message = "lock_mode must be GOVERNANCE or COMPLIANCE."
  }
}

variable "retention_days" {
  type    = number
  default = null
}

variable "retention_years" {
  type    = number
  default = null
  validation {
    condition     = (var.retention_years == null) != (var.retention_days == null)
    error_message = "Set exactly one of retention_days or retention_years."
  }
}

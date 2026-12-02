variable "environment" {
  description = "Deployment environment."
  type        = string
  default     = "staging"

  validation {
    condition     = contains(["staging", "production"], var.environment)
    error_message = "environment must be staging or production."
  }
}

variable "retention_days" {
  description = "Days to keep non-current object versions."
  type        = number
  default     = 30
}

locals {
  is_production = var.environment == "production"
}

variable "subscription_id" {
  type = string
}

variable "location" {
  description = "Frankfurt, so that everything stays in the EU."
  type        = string
  default     = "germanywestcentral"
}

variable "name" {
  type    = string
  default = "cloud-deploy-kit"
}

variable "short_name" {
  description = "For the services whose names must be unique in the world and may only hold letters and digits."
  type        = string
  default     = "clouddeploykit"
}

variable "state_passphrase" {
  type      = string
  sensitive = true
  validation {
    condition     = length(var.state_passphrase) >= 16
    error_message = "Use at least 16 characters."
  }
}

variable "image_tag" {
  type = string
}

variable "alert_email" {
  type      = string
  sensitive = true
}

variable "use_model" {
  type    = bool
  default = false
}

variable "model" {
  type    = string
  default = "claude-sonnet-5-6"
}

variable "daily_limit_usd" {
  type    = number
  default = 1
}

variable "monthly_limit_usd" {
  type    = number
  default = 10
}

variable "cloud_budget" {
  description = "Azure warns near this amount, in the currency of the subscription."
  type        = number
  default     = 65
}

variable "budget_start" {
  description = "First day of a month, such as 2027-01-01T00:00:00Z."
  type        = string
}

variable "github_subject" {
  description = "Who may release: the subject GitHub puts into its token for the environment \"production\"."
  type        = string
}

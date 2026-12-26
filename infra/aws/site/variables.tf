variable "region" {
  type    = string
  default = "eu-central-1"
}

variable "name" {
  type    = string
  default = "cloud-deploy-kit"
}

variable "state_key" {
  description = "ARN of the KMS key made by the bootstrap part."
  type        = string
}

variable "registry" {
  description = "Host name of the image registry made by the bootstrap part."
  type        = string
}

variable "image_tag" {
  description = "Tag of the first images. Later releases are made by the workflow, and this value is then ignored."
  type        = string
}

variable "alert_email" {
  description = "Where alarms go. AWS sends a message there first that has to be confirmed."
  type        = string
  sensitive   = true
}

variable "use_model" {
  description = "false: the demo runs offline and the gate gets no key. Set it to true after storing the key."
  type        = bool
  default     = false
}

variable "model" {
  description = "Which model answers. It has to be in the gate's price table."
  type        = string
  default     = "claude-sonnet-5-6"
}

variable "daily_limit_usd" {
  description = "Hard limit for model calls per UTC day."
  type        = number
  default     = 1
}

variable "monthly_limit_usd" {
  description = "Hard limit for model calls per UTC month."
  type        = number
  default     = 10
}

variable "visitor_percent" {
  description = "How much of the daily limit one visitor may use."
  type        = number
  default     = 20
}

variable "cloud_budget_usd" {
  description = "AWS warns when the month's bill comes near this. It is a warning, not a limit."
  type        = number
  default     = 65
}

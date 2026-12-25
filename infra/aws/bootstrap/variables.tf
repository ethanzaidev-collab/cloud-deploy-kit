variable "region" {
  description = "AWS region. Frankfurt keeps everything the demo stores in the EU."
  type        = string
  default     = "eu-central-1"
}

variable "name" {
  description = "Prefix of every resource name."
  type        = string
  default     = "cloud-deploy-kit"
}

variable "state_passphrase" {
  description = "Encrypts this part's state. Set it as TF_VAR_state_passphrase and keep it in a password manager."
  type        = string
  sensitive   = true

  validation {
    condition     = length(var.state_passphrase) >= 16
    error_message = "Use at least 16 characters."
  }
}

variable "github_repository" {
  description = "owner/name of the repository whose workflow may release."
  type        = string
  default     = "ethanzaidev-collab/cloud-deploy-kit"
}

variable "github_owner_id" {
  description = "Numeric id of the owner: https://api.github.com/repos/OWNER/NAME shows it as owner.id."
  type        = number
}

variable "github_repository_id" {
  description = "Numeric id of the repository: the same page shows it as id."
  type        = number
}

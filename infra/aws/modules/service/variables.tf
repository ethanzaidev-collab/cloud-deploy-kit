variable "name" {
  type = string
}

variable "role_prefix" {
  description = "The release role may only hand out roles that start with <project>-task-."
  type        = string
}

variable "boundary" {
  type = object({ account = string, region = string })
}

variable "cluster_arn" {
  type = string
}

variable "vpc_id" {
  type = string
}

variable "subnet_ids" {
  type = list(string)
}

variable "balancer_sg_id" {
  type = string
}

variable "target_group_arn" {
  type = string
}

variable "entry" {
  description = "Which container the balancer talks to."
  type        = object({ container = string, port = number })
}

variable "log_group" {
  type = string
}

variable "cpu" {
  type = number
}

variable "memory" {
  type = number
}

variable "volumes" {
  description = "Folders that containers of one task share. They are empty at the start and gone at the end."
  type        = list(string)
  default     = []
}

variable "containers" {
  type = list(object({
    name        = string
    image       = string
    essential   = optional(bool, true)
    environment = optional(map(string), {})
    secrets     = optional(map(string), {})
    mounts      = optional(map(string), {})
    read_only   = optional(list(string), [])
    port        = optional(number)
    health_path = optional(string)
    after       = optional(string)
  }))
}

variable "task_policy" {
  description = "What the running code may do in the account."
  type        = string
}

variable "secret_arns" {
  type    = list(string)
  default = []
}

variable "egress_to_gate" {
  type    = object({ security_group = string, port = number })
  default = null
}

variable "rollback_alarms" {
  type = list(string)
}

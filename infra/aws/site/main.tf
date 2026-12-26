provider "aws" {
  region = var.region
  default_tags {
    tags = { project = var.name, part = "site" }
  }
}

data "aws_caller_identity" "me" {}

locals {
  image     = { for part in ["app", "edge", "archive", "gate"] : part => "${var.registry}/${var.name}/${part}:${var.image_tag}" }
  boundary  = { account = data.aws_caller_identity.me.account_id, region = var.region }
  site_url  = "https://${module.entrance.domain}"
  gate_url  = "http://${module.entrance.balancer_dns}:8080"
  gate_port = 8080
  edge_port = 8000
}

module "network" {
  source = "../modules/network"
  name   = var.name
  region = var.region
  zones  = [for letter in ["a", "b"] : "${var.region}${letter}"]
}

module "ledger" {
  source = "../modules/ledger"
  name   = var.name
}

module "archive" {
  source  = "../modules/archive"
  name    = var.name
  account = local.boundary.account
}

module "entrance" {
  source             = "../modules/entrance"
  name               = var.name
  vpc_id             = module.network.vpc_id
  private_subnet_ids = module.network.private_subnet_ids
  edge_port          = local.edge_port
  gate_port          = local.gate_port
}

resource "aws_ecs_cluster" "this" {
  #checkov:skip=CKV_AWS_65:Container Insights bills per metric. The alarms use the services' own log lines instead.
  name = var.name
}

resource "aws_cloudwatch_log_group" "service" {
  #checkov:skip=CKV_AWS_158:Encrypted with the service's own key. The lines hold no questions, addresses or keys.
  #checkov:skip=CKV_AWS_338:Two weeks is what the demo needs; keeping less is the point.
  for_each          = toset(["web", "gate"])
  name              = "/${var.name}/${each.key}"
  retention_in_days = 14
}

module "web" {
  source           = "../modules/service"
  name             = "${var.name}-web"
  role_prefix      = "${var.name}-task-web"
  boundary         = local.boundary
  cluster_arn      = aws_ecs_cluster.this.arn
  vpc_id           = module.network.vpc_id
  subnet_ids       = module.network.public_subnet_ids
  balancer_sg_id   = module.entrance.balancer_sg_id
  target_group_arn = module.entrance.web_target_group_arn
  entry            = { container = "edge", port = local.edge_port }
  log_group        = aws_cloudwatch_log_group.service["web"].name
  cpu              = 512
  memory           = 1024
  volumes          = ["audit", "scratch"]
  rollback_alarms  = [module.monitoring.server_errors_alarm]
  egress_to_gate   = { security_group = module.entrance.balancer_sg_id, port = local.gate_port }
  task_policy      = module.archive.write_policy
  containers = [
    {
      name  = "app"
      image = local.image.app
      environment = {
        ANTHROPIC_BASE_URL = local.gate_url
        ANTHROPIC_MODEL    = var.model
      }
      mounts      = { audit = "/var/audit", scratch = "/tmp" }
      health_path = "http://127.0.0.1:8501/_stcore/health"
      port        = 8501
    },
    {
      name  = "edge"
      image = local.image.edge
      environment = {
        EDGE_PUBLIC_ORIGIN = local.site_url
        EDGE_APP_HOST      = "127.0.0.1" # containers of one task share a network address
        EDGE_GATE_URL      = local.gate_url
        # CloudFront adds the visitor's address to the end of this header, then the balancer adds
        # CloudFront's. Whatever a visitor writes into it stands before those two.
        EDGE_CLIENT_HEADER   = "X-Forwarded-For"
        EDGE_CLIENT_HOPS     = "2"
        EDGE_TRUSTED_PROXIES = join(",", module.network.private_cidrs)
      }
      health_path = "http://127.0.0.1:${local.edge_port}/healthz"
      port        = local.edge_port
      after       = "app"
    },
    {
      name      = "archive"
      image     = local.image.archive
      essential = false # restarted on its own; losing it must not take the site down
      environment = {
        ARCHIVE_BUCKET = module.archive.bucket
        AWS_REGION     = var.region
      }
      mounts    = { audit = "/var/audit" }
      read_only = ["audit"]
    },
  ]
  depends_on = [module.entrance]
}

module "gate" {
  source           = "../modules/service"
  name             = "${var.name}-gate"
  role_prefix      = "${var.name}-task-gate"
  boundary         = local.boundary
  cluster_arn      = aws_ecs_cluster.this.arn
  vpc_id           = module.network.vpc_id
  subnet_ids       = module.network.public_subnet_ids
  balancer_sg_id   = module.entrance.balancer_sg_id
  target_group_arn = module.entrance.gate_target_group_arn
  entry            = { container = "gate", port = local.gate_port }
  log_group        = aws_cloudwatch_log_group.service["gate"].name
  cpu              = 256
  memory           = 512
  rollback_alarms  = []
  task_policy      = module.ledger.gate_policy
  secret_arns      = [aws_secretsmanager_secret.model_key.arn]
  containers = [{
    name  = "gate"
    image = local.image.gate
    environment = {
      GATE_MODE              = var.use_model ? "auto" : "offline"
      GATE_MODELS            = var.model
      GATE_DAILY_LIMIT_USD   = tostring(var.daily_limit_usd)
      GATE_MONTHLY_LIMIT_USD = tostring(var.monthly_limit_usd)
      GATE_VISITOR_PERCENT   = tostring(var.visitor_percent)
      GATE_LEDGER_TABLE      = module.ledger.table
      AWS_REGION             = var.region
    }
    secrets     = var.use_model ? { ANTHROPIC_API_KEY = aws_secretsmanager_secret.model_key.arn } : {}
    health_path = "http://127.0.0.1:${local.gate_port}/healthz"
    port        = local.gate_port
  }]
  depends_on = [module.entrance]
}

# The code makes an empty secret. Its value is stored by hand (see the runbook), so it is never in
# this repository, in the state or in a plan.
resource "aws_secretsmanager_secret" "model_key" {
  #checkov:skip=CKV2_AWS_57:The provider's keys cannot be rotated by AWS. The runbook has the manual steps.
  #checkov:skip=CKV_AWS_149:The account's own Secrets Manager key is enough here and costs nothing.
  name                    = "${var.name}/model-key"
  description             = "API key of the model provider. Only the gate may read it."
  recovery_window_in_days = 0 # so that the demo can be torn down and set up again on the same day
}

module "monitoring" {
  source           = "../modules/monitoring"
  name             = var.name
  region           = var.region
  account          = local.boundary.account
  alert_email      = var.alert_email
  log_groups       = { for part, group in aws_cloudwatch_log_group.service : part => group.name }
  balancer         = module.entrance.balancer_suffix
  web_target       = module.entrance.web_target_suffix
  gate_target      = module.entrance.gate_target_suffix
  cluster_arn      = aws_ecs_cluster.this.arn
  cloud_budget_usd = var.cloud_budget_usd
}

terraform {
  required_version = ">= 1.12.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.75"
    }
  }
}


# One Fargate service: a task that replaces itself when it dies, and releases that undo themselves.

locals {
  trust = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Condition = {
        StringEquals = { "aws:SourceAccount" = var.boundary.account }
        ArnLike      = { "aws:SourceArn" = "arn:aws:ecs:${var.boundary.region}:${var.boundary.account}:*" }
      }
    }]
  })
}

# --- what AWS needs in order to start the task -------------------------------------------------

resource "aws_iam_role" "start" {
  name               = "${var.role_prefix}-start"
  description        = "Used by ECS itself to pull images, open log streams and read this task's secrets"
  assume_role_policy = local.trust
}

data "aws_iam_policy_document" "start" {
  statement {
    sid       = "LogInToTheRegistry" # the call has no resource to narrow it to
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    sid       = "PullImages"
    actions   = ["ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
    resources = ["arn:aws:ecr:${var.boundary.region}:${var.boundary.account}:repository/${split("/", var.containers[0].image)[1]}/*"]
  }
  statement {
    sid       = "WriteItsOwnLog"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["arn:aws:logs:${var.boundary.region}:${var.boundary.account}:log-group:${var.log_group}:*"]
  }
  dynamic "statement" {
    for_each = length(var.secret_arns) > 0 ? [1] : []
    content {
      sid       = "ReadItsOwnSecrets"
      actions   = ["secretsmanager:GetSecretValue"]
      resources = var.secret_arns
    }
  }
}

resource "aws_iam_role_policy" "start" {
  name   = "start"
  role   = aws_iam_role.start.id
  policy = data.aws_iam_policy_document.start.json
}

# --- what the running code may do ----------------------------------------------------------------

resource "aws_iam_role" "run" {
  name               = "${var.role_prefix}-run"
  description        = "The rights of the code inside the task. All its containers share them."
  assume_role_policy = local.trust
}

resource "aws_iam_role_policy" "run" {
  name   = "run"
  role   = aws_iam_role.run.id
  policy = var.task_policy
}

# --- network -------------------------------------------------------------------------------------

resource "aws_security_group" "task" {
  name        = var.name
  description = "Tasks of ${var.name}"
  vpc_id      = var.vpc_id
}

resource "aws_vpc_security_group_ingress_rule" "from_balancer" {
  security_group_id            = aws_security_group.task.id
  description                  = "The load balancer, and nobody else"
  referenced_security_group_id = var.balancer_sg_id
  from_port                    = var.entry.port
  to_port                      = var.entry.port
  ip_protocol                  = "tcp"
}

resource "aws_vpc_security_group_egress_rule" "balancer_to_task" {
  security_group_id            = var.balancer_sg_id
  description                  = "Requests and health checks to ${var.name}"
  referenced_security_group_id = aws_security_group.task.id
  from_port                    = var.entry.port
  to_port                      = var.entry.port
  ip_protocol                  = "tcp"
}

resource "aws_vpc_security_group_egress_rule" "https" {
  security_group_id = aws_security_group.task.id
  description       = "Registry, logs, secrets and, for the gate, the model provider. HTTPS only."
  cidr_ipv4         = "0.0.0.0/0"
  from_port         = 443
  to_port           = 443
  ip_protocol       = "tcp"
}

resource "aws_vpc_security_group_egress_rule" "to_gate" {
  count                        = var.egress_to_gate == null ? 0 : 1
  security_group_id            = aws_security_group.task.id
  description                  = "The gate, through the balancer"
  referenced_security_group_id = var.egress_to_gate.security_group
  from_port                    = var.egress_to_gate.port
  to_port                      = var.egress_to_gate.port
  ip_protocol                  = "tcp"
}

resource "aws_vpc_security_group_ingress_rule" "gate_door" {
  count                        = var.egress_to_gate == null ? 0 : 1
  security_group_id            = var.egress_to_gate.security_group
  description                  = "Calls to the gate from ${var.name}"
  referenced_security_group_id = aws_security_group.task.id
  from_port                    = var.egress_to_gate.port
  to_port                      = var.egress_to_gate.port
  ip_protocol                  = "tcp"
}

# --- the task --------------------------------------------------------------------------------------

resource "aws_ecs_task_definition" "this" {
  family                   = var.name
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.cpu
  memory                   = var.memory
  execution_role_arn       = aws_iam_role.start.arn
  task_role_arn            = aws_iam_role.run.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64" # what the tests ran on
  }

  dynamic "volume" {
    for_each = toset(var.volumes)
    content {
      name = volume.value
    }
  }

  container_definitions = jsonencode([for c in var.containers : {
    name                   = c.name
    image                  = c.image
    essential              = c.essential
    readonlyRootFilesystem = true
    user                   = "10001:10001"
    linuxParameters        = { capabilities = { drop = ["ALL"] }, initProcessEnabled = true }
    stopTimeout            = 30
    restartPolicy          = c.essential ? null : { enabled = true, restartAttemptPeriod = 60 }
    environment            = [for name in sort(keys(c.environment)) : { name = name, value = c.environment[name] }]
    secrets                = [for name in sort(keys(c.secrets)) : { name = name, valueFrom = c.secrets[name] }]
    portMappings           = c.port == null ? [] : [{ containerPort = c.port, protocol = "tcp" }]
    mountPoints            = [for v in sort(keys(c.mounts)) : { sourceVolume = v, containerPath = c.mounts[v], readOnly = contains(c.read_only, v) }]
    dependsOn              = c.after == null ? [] : [{ containerName = c.after, condition = "HEALTHY" }]
    healthCheck = c.health_path == null ? null : {
      command = ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('${c.health_path}', timeout=10)"]
      # Two minutes of patience. A crash ends the process and is noticed at once. Under heavy load
      # answers only take long, and replacing the task then would end every visit and help nobody.
      interval    = 15
      timeout     = 12
      retries     = 8
      startPeriod = 60
    }
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        "awslogs-group"         = var.log_group
        "awslogs-region"        = var.boundary.region
        "awslogs-stream-prefix" = c.name
        "mode"                  = "non-blocking" # a slow log service must not stop answers
        "max-buffer-size"       = "4m"
      }
    }
  }])
}

resource "aws_ecs_service" "this" {
  #checkov:skip=CKV_AWS_333:The public address is the way out without a NAT gateway. No security group rule lets anything in on it.
  name                               = var.name
  cluster                            = var.cluster_arn
  task_definition                    = aws_ecs_task_definition.this.arn
  desired_count                      = 1
  launch_type                        = "FARGATE"
  platform_version                   = "LATEST"
  propagate_tags                     = "SERVICE"
  health_check_grace_period_seconds  = 90
  deployment_minimum_healthy_percent = 100 # the old task stays until the new one is healthy
  deployment_maximum_percent         = 200
  wait_for_steady_state              = true

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  dynamic "alarms" {
    for_each = length(var.rollback_alarms) > 0 ? [1] : []
    content {
      enable      = true
      rollback    = true
      alarm_names = var.rollback_alarms
    }
  }

  network_configuration {
    subnets          = var.subnet_ids
    security_groups  = [aws_security_group.task.id]
    assign_public_ip = true
  }

  load_balancer {
    target_group_arn = var.target_group_arn
    container_name   = var.entry.container
    container_port   = var.entry.port
  }

  lifecycle {
    # Releases belong to the workflow. Without this, the next change of the infrastructure would
    # quietly bring back the first image.
    ignore_changes = [task_definition]
  }

  depends_on = [aws_iam_role_policy.start, aws_iam_role_policy.run, aws_vpc_security_group_egress_rule.https]
}

output "service" { value = aws_ecs_service.this.name }

output "containers" { value = aws_ecs_task_definition.this.container_definitions }

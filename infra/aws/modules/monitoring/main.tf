terraform {
  required_version = ">= 1.12.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.75"
    }
  }
}


# Alarms a person should act on, one dashboard, and a warning about the bill. The services write one
# JSON object per line; six metrics are read out of those lines.

variable "name" { type = string }
variable "region" { type = string }
variable "account" { type = string }
variable "log_groups" { type = map(string) }
variable "balancer" { type = string }
variable "web_target" { type = string }
variable "gate_target" { type = string }
variable "cluster_arn" { type = string }
variable "cloud_budget_usd" { type = number }
variable "alert_email" {
  type      = string
  sensitive = true
}

locals {
  space = "CloudDeployKit"
  metrics = {
    BudgetUsedPercent = { group = "gate", pattern = "{ $.event = \"budget\" }", value = "$.used_percent" }
    OfflineForBudget  = { group = "gate", pattern = "{ $.event = \"answered_offline\" && ($.reason = \"daily_budget\" || $.reason = \"monthly_budget\") }", value = "1" }
    MoneyProblems     = { group = "gate", pattern = "{ $.event = \"over_reservation\" || $.event = \"ledger_unreadable\" || $.event = \"reserve_failed\" || $.event = \"settle_failed\" }", value = "1" }
    ProviderProblems  = { group = "gate", pattern = "{ $.event = \"upstream_refused\" || $.event = \"upstream_unreachable\" || $.event = \"upstream_failed\" }", value = "1" }
    AuditProblems     = { group = "web", pattern = "{ $.event = \"audit_log_rewritten\" || $.event = \"audit_log_not_stored\" }", value = "1" }
    QuestionMs        = { group = "web", pattern = "{ $.event = \"question\" }", value = "$.ms" }
  }
  alarms = {
    budget-almost-used  = { metric = "BudgetUsedPercent", statistic = "Maximum", over = 80, text = "More than 80% of a model budget is booked. Runbook: a cost alarm." }
    budget-used-up      = { metric = "OfflineForBudget", statistic = "Sum", over = 0, text = "The model budget is used up; visitors get offline answers. Runbook: a cost alarm." }
    money-problem       = { metric = "MoneyProblems", statistic = "Sum", over = 0, text = "The ledger failed or a price is wrong. Runbook: the ledger does not answer." }
    model-not-answering = { metric = "ProviderProblems", statistic = "Sum", over = 2, text = "The model provider refuses calls or cannot be reached. Runbook: the model does not answer." }
    audit-problem       = { metric = "AuditProblems", statistic = "Sum", over = 0, text = "The audit log was rewritten or could not be stored. Runbook: restore." }
    slow-answers        = { metric = "QuestionMs", statistic = "p95", over = 30000, text = "One question in twenty takes longer than 30 seconds. Runbook: answers are slow." }
  }
}

resource "aws_cloudwatch_log_metric_filter" "line" {
  for_each       = local.metrics
  name           = each.key
  log_group_name = var.log_groups[each.value.group]
  pattern        = each.value.pattern
  metric_transformation {
    namespace = local.space
    name      = each.key
    value     = each.value.value
  }
}

resource "aws_sns_topic" "alarms" {
  #checkov:skip=CKV_AWS_26:The messages say "the site is slow". They hold nothing secret, and CloudWatch could not use the default key.
  name = "${var.name}-alarms"
}

data "aws_iam_policy_document" "alarms" {
  statement {
    sid       = "OnlyThisAccountsAlarms"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alarms.arn]
    principals {
      type        = "Service"
      identifiers = ["cloudwatch.amazonaws.com", "events.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [var.account]
    }
  }
}

resource "aws_sns_topic_policy" "alarms" {
  arn    = aws_sns_topic.alarms.arn
  policy = data.aws_iam_policy_document.alarms.json
}

resource "aws_sns_topic_subscription" "email" {
  topic_arn = aws_sns_topic.alarms.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

resource "aws_cloudwatch_metric_alarm" "line" {
  for_each            = local.alarms
  alarm_name          = "${var.name}-${each.key}"
  alarm_description   = each.value.text
  namespace           = local.space
  metric_name         = each.value.metric
  statistic           = startswith(each.value.statistic, "p") ? null : each.value.statistic
  extended_statistic  = startswith(each.value.statistic, "p") ? each.value.statistic : null
  period              = 300
  evaluation_periods  = 1
  comparison_operator = "GreaterThanThreshold"
  threshold           = each.value.over
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
  ok_actions          = [aws_sns_topic.alarms.arn]
  depends_on          = [aws_cloudwatch_log_metric_filter.line]
}

resource "aws_cloudwatch_metric_alarm" "down" {
  for_each            = { site = var.web_target, gate = var.gate_target }
  alarm_name          = "${var.name}-${each.key}-down"
  alarm_description   = "No healthy task behind the ${each.key}. Runbook: the site is down."
  namespace           = "AWS/ApplicationELB"
  metric_name         = "HealthyHostCount"
  dimensions          = { LoadBalancer = var.balancer, TargetGroup = each.value }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 2
  comparison_operator = "LessThanThreshold"
  threshold           = 1
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
  ok_actions          = [aws_sns_topic.alarms.arn]
}

# Also watched during a release: when it goes off, ECS goes back to the version before.
resource "aws_cloudwatch_metric_alarm" "server_errors" {
  alarm_name          = "${var.name}-server-errors"
  alarm_description   = "The site answers with errors. Runbook: the site is down."
  namespace           = "AWS/ApplicationELB"
  metric_name         = "HTTPCode_Target_5XX_Count"
  dimensions          = { LoadBalancer = var.balancer, TargetGroup = var.web_target }
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 2
  comparison_operator = "GreaterThanThreshold"
  threshold           = 5
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
  ok_actions          = [aws_sns_topic.alarms.arn]
}

resource "aws_cloudwatch_event_rule" "release_failed" {
  name        = "${var.name}-release-failed"
  description = "A release did not become healthy and was undone"
  event_pattern = jsonencode({
    source        = ["aws.ecs"]
    "detail-type" = ["ECS Deployment State Change"]
    resources     = [{ prefix = replace(var.cluster_arn, ":cluster/", ":service/") }]
    detail        = { eventName = ["SERVICE_DEPLOYMENT_FAILED"] }
  })
}

resource "aws_cloudwatch_event_target" "release_failed" {
  rule = aws_cloudwatch_event_rule.release_failed.name
  arn  = aws_sns_topic.alarms.arn
}

# Late by design (AWS updates the figures a few times a day) and only a warning. The hard limit for
# model calls is the gate's.
resource "aws_budgets_budget" "cloud" {
  name         = var.name
  budget_type  = "COST"
  limit_amount = tostring(var.cloud_budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  dynamic "notification" {
    for_each = toset(["ACTUAL 50", "ACTUAL 80", "ACTUAL 100", "FORECASTED 100"])
    content {
      comparison_operator        = "GREATER_THAN"
      notification_type          = split(" ", notification.value)[0]
      threshold                  = tonumber(split(" ", notification.value)[1])
      threshold_type             = "PERCENTAGE"
      subscriber_email_addresses = [var.alert_email]
    }
  }
}

resource "aws_cloudwatch_dashboard" "this" {
  dashboard_name = var.name
  dashboard_body = jsonencode({
    widgets = [
      { type = "metric", x = 0, y = 0, width = 12, height = 6, properties = {
        title       = "Model budget used, percent", region = var.region, stat = "Maximum", period = 300, yAxis = { left = { min = 0, max = 100 } }
        metrics     = [[local.space, "BudgetUsedPercent"]]
        annotations = { horizontal = [{ value = 100, label = "hard limit" }] }
      } },
      { type = "metric", x = 12, y = 0, width = 12, height = 6, properties = {
        title   = "Time to an answer, ms", region = var.region, period = 300
        metrics = [[local.space, "QuestionMs", { stat = "p50", label = "half are faster than" }], [local.space, "QuestionMs", { stat = "p95", label = "95% are faster than" }]]
      } },
      { type = "metric", x = 0, y = 6, width = 12, height = 6, properties = {
        title   = "Page requests and errors", region = var.region, stat = "Sum", period = 300
        metrics = [["AWS/ApplicationELB", "RequestCount", "LoadBalancer", var.balancer, "TargetGroup", var.web_target], [".", "HTTPCode_Target_5XX_Count", ".", ".", ".", "."]]
      } },
      { type = "log", x = 12, y = 6, width = 12, height = 6, properties = {
        title = "Latest problems: copy a trace to follow it", region = var.region, view = "table"
        query = "SOURCE '${var.log_groups.web}' | SOURCE '${var.log_groups.gate}' | fields @timestamp, service, event, trace | filter level = 'error' | sort @timestamp desc | limit 20"
      } },
    ]
  })
}

output "server_errors_alarm" { value = aws_cloudwatch_metric_alarm.server_errors.alarm_name }
output "dashboard_url" { value = "https://${var.region}.console.aws.amazon.com/cloudwatch/home?region=${var.region}#dashboards/dashboard/${var.name}" }

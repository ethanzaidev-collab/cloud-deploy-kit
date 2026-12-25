# Evaluates the whole configuration against a pretend AWS: no account, no cost. It checks what the
# syntax check cannot see. Run it with "make infra".

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = { account_id = "111122223333" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{}" }
  }
  mock_resource "aws_cloudfront_distribution" {
    defaults = { domain_name = "d111111abcdef8.cloudfront.net" }
  }
  mock_resource "aws_lb" {
    defaults = {
      arn        = "arn:aws:elasticloadbalancing:eu-central-1:111122223333:loadbalancer/app/kit/50dc6c495c0c9188"
      dns_name   = "internal-kit.eu-central-1.elb.amazonaws.com"
      arn_suffix = "app/kit/50dc6c495c0c9188"
    }
  }
  mock_resource "aws_lb_target_group" {
    defaults = { arn = "arn:aws:elasticloadbalancing:eu-central-1:111122223333:targetgroup/kit/73e2d6bc24d8a067" }
  }
  mock_resource "aws_lb_listener" {
    defaults = { arn = "arn:aws:elasticloadbalancing:eu-central-1:111122223333:listener/app/kit/50dc6c495c0c9188/f2f7dc8efc522ab2" }
  }
  mock_resource "aws_ecs_cluster" {
    defaults = { arn = "arn:aws:ecs:eu-central-1:111122223333:cluster/kit" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::111122223333:role/kit" }
  }
  mock_resource "aws_secretsmanager_secret" {
    defaults = { arn = "arn:aws:secretsmanager:eu-central-1:111122223333:secret:kit/model-key-AbCdEf" }
  }
  mock_resource "aws_dynamodb_table" {
    defaults = { arn = "arn:aws:dynamodb:eu-central-1:111122223333:table/kit" }
  }
  mock_resource "aws_sns_topic" {
    defaults = { arn = "arn:aws:sns:eu-central-1:111122223333:kit" }
  }
  mock_resource "aws_ecs_task_definition" {
    defaults = { arn = "arn:aws:ecs:eu-central-1:111122223333:task-definition/kit:1" }
  }
}

variables {
  state_key   = "arn:aws:kms:eu-central-1:111122223333:key/00000000-0000-0000-0000-000000000000"
  registry    = "111122223333.dkr.ecr.eu-central-1.amazonaws.com"
  image_tag   = "abc123"
  alert_email = "alarms@demo.example"
}

run "with_a_model" {
  variables {
    use_model = true
  }

  assert {
    condition     = [for c in jsondecode(module.gate.containers) : c.name if length(c.secrets) > 0] == ["gate"]
    error_message = "The gate has to be given the key."
  }
  assert {
    condition     = alltrue([for c in jsondecode(module.web.containers) : length(c.secrets) == 0])
    error_message = "No container beside the visitors' application may hold a secret."
  }
  assert {
    condition = alltrue([
      for c in concat(jsondecode(module.web.containers), jsondecode(module.gate.containers)) :
      c.readonlyRootFilesystem && c.user == "10001:10001" && c.linuxParameters.capabilities.drop == ["ALL"]
    ])
    error_message = "Every container runs without root, without capabilities and on a read-only file system."
  }
  assert {
    condition     = alltrue([for c in concat(jsondecode(module.web.containers), jsondecode(module.gate.containers)) : endswith(c.image, ":abc123")])
    error_message = "All containers come from the same release."
  }
  assert {
    condition     = { for e in jsondecode(module.gate.containers)[0].environment : e.name => e.value }["GATE_DAILY_LIMIT_USD"] == "1"
    error_message = "The daily limit has to reach the gate."
  }
  assert {
    condition     = output.url == "https://d111111abcdef8.cloudfront.net"
    error_message = "The address is CloudFront's."
  }
}

run "offline_by_default" {
  assert {
    condition     = length(jsondecode(module.gate.containers)[0].secrets) == 0
    error_message = "Without use_model the key is not even asked for, so an empty secret cannot stop the first start."
  }
  assert {
    condition     = { for e in jsondecode(module.gate.containers)[0].environment : e.name => e.value }["GATE_MODE"] == "offline"
    error_message = "Without use_model the gate is offline."
  }
}

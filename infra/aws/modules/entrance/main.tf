terraform {
  required_version = ">= 1.12.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.75"
    }
  }
}


# The way in: CloudFront for HTTPS and for the files that never change, then a load balancer that has
# no public address. The same balancer has a second door, for the site's own calls to the gate.

variable "name" { type = string }
variable "vpc_id" { type = string }
variable "private_subnet_ids" { type = list(string) }
variable "edge_port" { type = number }
variable "gate_port" { type = number }

data "aws_ec2_managed_prefix_list" "cloudfront" {
  name = "com.amazonaws.global.cloudfront.origin-facing"
}

resource "aws_security_group" "balancer" {
  #checkov:skip=CKV2_AWS_5:Attached to the load balancer below.
  name        = "${var.name}-balancer"
  description = "Internal load balancer"
  vpc_id      = var.vpc_id
}

resource "aws_vpc_security_group_ingress_rule" "from_cloudfront" {
  #checkov:skip=CKV_AWS_260:Open to CloudFront's addresses only, and the balancer has no public address.
  security_group_id = aws_security_group.balancer.id
  description       = "Visitors, through CloudFront"
  prefix_list_id    = data.aws_ec2_managed_prefix_list.cloudfront.id
  from_port         = 80
  to_port           = 80
  ip_protocol       = "tcp"
}

resource "aws_lb" "this" {
  #checkov:skip=CKV_AWS_91:Access logs would store visitors' addresses, which this demo does not keep.
  #checkov:skip=CKV2_AWS_20:Visitors are redirected to HTTPS by CloudFront, before they get here.
  #checkov:skip=CKV_AWS_150:The demo is meant to be torn down with one command.
  #checkov:skip=CKV2_AWS_28:A web application firewall starts at 6 USD a month and does not see the questions, which travel inside a WebSocket. The edge counts those.
  name                       = var.name
  internal                   = true
  load_balancer_type         = "application"
  subnets                    = var.private_subnet_ids
  security_groups            = [aws_security_group.balancer.id]
  drop_invalid_header_fields = true
  desync_mitigation_mode     = "strictest"
  idle_timeout               = 120 # the edge pings every open WebSocket far more often
}

resource "aws_lb_target_group" "web" {
  #checkov:skip=CKV_AWS_378:The task has no certificate. This hop stays inside the VPC.
  name                 = "${var.name}-web"
  vpc_id               = var.vpc_id
  target_type          = "ip"
  protocol             = "HTTP"
  port                 = var.edge_port
  deregistration_delay = 30
  health_check {
    path                = "/readyz" # answers only when the application behind the edge answers
    interval            = 15
    timeout             = 12
    healthy_threshold   = 2
    unhealthy_threshold = 8 # two minutes: slow under load is not dead
  }
  # During a release both versions run for a moment. A visitor's page, files and WebSocket have to
  # come from the same one.
  stickiness {
    type            = "lb_cookie"
    cookie_duration = 3600
  }
}

resource "aws_lb_target_group" "gate" {
  #checkov:skip=CKV_AWS_378:This hop stays inside the VPC.
  name                 = "${var.name}-gate"
  vpc_id               = var.vpc_id
  target_type          = "ip"
  protocol             = "HTTP"
  port                 = var.gate_port
  deregistration_delay = 65 # longer than the gate waits for the provider, so no paid call is cut off
  health_check {
    path                = "/healthz"
    interval            = 15
    timeout             = 12
    healthy_threshold   = 2
    unhealthy_threshold = 8 # two minutes: slow under load is not dead
  }
}

resource "aws_lb_listener" "web" {
  #checkov:skip=CKV_AWS_2:CloudFront ends TLS. A certificate here needs a domain of our own; see the README's known limits.
  #checkov:skip=CKV_AWS_103:As above.
  load_balancer_arn = aws_lb.this.arn
  port              = 80
  protocol          = "HTTP"
  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.web.arn
  }
}

resource "aws_lb_listener" "gate" {
  #checkov:skip=CKV_AWS_2:Only the web tasks can reach this port, inside the VPC.
  #checkov:skip=CKV_AWS_103:As above.
  load_balancer_arn = aws_lb.this.arn
  port              = var.gate_port
  protocol          = "HTTP"
  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.gate.arn
  }
}

resource "aws_cloudfront_vpc_origin" "balancer" {
  vpc_origin_endpoint_config {
    name                   = var.name
    arn                    = aws_lb.this.arn
    http_port              = 80
    https_port             = 443
    origin_protocol_policy = "http-only"
    origin_ssl_protocols {
      items    = ["TLSv1.2"]
      quantity = 1
    }
  }
  depends_on = [aws_lb_listener.web]
}

data "aws_cloudfront_cache_policy" "managed" {
  for_each = { off = "Managed-CachingDisabled", on = "Managed-CachingOptimized" }
  name     = each.value
}

data "aws_cloudfront_origin_request_policy" "visitor" {
  # Passes everything on. CloudFront adds the visitor's address to the end of X-Forwarded-For.
  name = "Managed-AllViewer"
}

resource "aws_cloudfront_distribution" "this" {
  #checkov:skip=CKV_AWS_86:Access logs would store visitors' addresses, which this demo does not keep.
  #checkov:skip=CKV_AWS_68:See the load balancer: a firewall here does not see the questions.
  #checkov:skip=CKV2_AWS_47:As above.
  #checkov:skip=CKV_AWS_174:The minimum TLS version can only be set together with a certificate for a domain of our own.
  #checkov:skip=CKV2_AWS_42:As above.
  #checkov:skip=CKV_AWS_310:There is one origin; a second would double the cost of the demo.
  #checkov:skip=CKV_AWS_305:The application serves its own start page.
  #checkov:skip=CKV2_AWS_32:The edge sets the security headers, so they are the same on every host and covered by its tests.
  #checkov:skip=CKV_AWS_374:The demo is for clients anywhere.
  enabled         = true
  is_ipv6_enabled = true
  comment         = var.name
  http_version    = "http2and3"
  price_class     = "PriceClass_All"

  origin {
    origin_id   = "balancer"
    domain_name = aws_lb.this.dns_name
    vpc_origin_config {
      vpc_origin_id            = aws_cloudfront_vpc_origin.balancer.id
      origin_read_timeout      = 60
      origin_keepalive_timeout = 60
    }
  }

  default_cache_behavior {
    target_origin_id         = "balancer"
    viewer_protocol_policy   = "redirect-to-https"
    allowed_methods          = ["GET", "HEAD"]
    cached_methods           = ["GET", "HEAD"]
    compress                 = true
    cache_policy_id          = data.aws_cloudfront_cache_policy.managed["off"].id
    origin_request_policy_id = data.aws_cloudfront_origin_request_policy.visitor.id
  }

  # Named after their content and never changed, so CloudFront keeps them and the task is left alone.
  ordered_cache_behavior {
    path_pattern           = "/static/*"
    target_origin_id       = "balancer"
    viewer_protocol_policy = "redirect-to-https"
    allowed_methods        = ["GET", "HEAD"]
    cached_methods         = ["GET", "HEAD"]
    compress               = true
    cache_policy_id        = data.aws_cloudfront_cache_policy.managed["on"].id
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    cloudfront_default_certificate = true
  }
}

output "domain" { value = aws_cloudfront_distribution.this.domain_name }
output "balancer_dns" { value = aws_lb.this.dns_name }
output "balancer_sg_id" { value = aws_security_group.balancer.id }
output "balancer_suffix" { value = aws_lb.this.arn_suffix }
output "web_target_group_arn" { value = aws_lb_target_group.web.arn }
output "web_target_suffix" { value = aws_lb_target_group.web.arn_suffix }
output "gate_target_group_arn" { value = aws_lb_target_group.gate.arn }
output "gate_target_suffix" { value = aws_lb_target_group.gate.arn_suffix }

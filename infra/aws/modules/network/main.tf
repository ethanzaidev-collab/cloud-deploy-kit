terraform {
  required_version = ">= 1.12.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.75"
    }
  }
}


# Two zones, because the load balancer insists on two. Tasks sit in the public subnets with an
# address of their own for the way out, which saves about 35 USD a month for a NAT gateway. Nothing
# can come in on those addresses: no security group allows it.

variable "name" { type = string }
variable "region" { type = string }
variable "zones" {
  description = "Written out, because a zone that AWS adds later must not move the subnets."
  type        = list(string)
}

locals {
  range   = "10.20.0.0/24"
  public  = { for i, zone in var.zones : zone => cidrsubnet(local.range, 2, i) }
  private = { for i, zone in var.zones : zone => cidrsubnet(local.range, 2, i + 2) }
}

resource "aws_vpc" "this" {
  #checkov:skip=CKV2_AWS_11:Flow logs would record visitors' traffic and cost money; the edge logs what matters without addresses.
  cidr_block           = local.range
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = var.name }
}

# The default group allows its members to talk to each other. Emptied, so that using it by mistake opens nothing.
resource "aws_default_security_group" "unused" {
  vpc_id = aws_vpc.this.id
}

# CloudFront also demands that an internet gateway exists before it connects to a private balancer.
resource "aws_internet_gateway" "this" {
  vpc_id = aws_vpc.this.id
}

resource "aws_subnet" "public" {
  for_each                = local.public
  vpc_id                  = aws_vpc.this.id
  availability_zone       = each.key
  cidr_block              = each.value
  map_public_ip_on_launch = false # the services ask for an address themselves
  tags                    = { Name = "${var.name}-public-${each.key}" }
}

resource "aws_subnet" "private" {
  for_each          = local.private
  vpc_id            = aws_vpc.this.id
  availability_zone = each.key
  cidr_block        = each.value
  tags              = { Name = "${var.name}-private-${each.key}" }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.this.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.this.id
  }
}

resource "aws_route_table_association" "public" {
  for_each       = aws_subnet.public
  subnet_id      = each.value.id
  route_table_id = aws_route_table.public.id
}

resource "aws_route_table" "private" {
  vpc_id = aws_vpc.this.id # no way out
}

resource "aws_route_table_association" "private" {
  for_each       = aws_subnet.private
  subnet_id      = each.value.id
  route_table_id = aws_route_table.private.id
}

# Free, and keeps the ledger and the archive off the internet path.
resource "aws_vpc_endpoint" "gateway" {
  for_each          = toset(["s3", "dynamodb"])
  vpc_id            = aws_vpc.this.id
  service_name      = "com.amazonaws.${var.region}.${each.key}"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.public.id]
}

output "vpc_id" { value = aws_vpc.this.id }
output "public_subnet_ids" { value = [for subnet in aws_subnet.public : subnet.id] }
output "private_subnet_ids" { value = [for subnet in aws_subnet.private : subnet.id] }
output "private_cidrs" { value = values(local.private) }

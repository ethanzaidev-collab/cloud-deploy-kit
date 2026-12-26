terraform {
  required_version = ">= 1.12.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.75"
    }
  }
}


# The record of what was spent. Deleting or rewinding it would hand out the budget a second time.

variable "name" { type = string }

resource "aws_dynamodb_table" "ledger" {
  #checkov:skip=CKV_AWS_119:Holds amounts and random ids. The default encryption costs nothing.
  #checkov:skip=CKV2_AWS_16:Billed per request, so there is no capacity to scale.
  name         = "${var.name}-ledger"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"

  attribute {
    name = "pk"
    type = "S"
  }

  ttl {
    attribute_name = "expires" # single calls; the totals carry no such field and stay
    enabled        = true
  }

  point_in_time_recovery {
    enabled                 = true
    recovery_period_in_days = 7
  }
}

# The gate may book and correct. It may read the switch but not touch it: only a person with their
# own credentials turns the demo off or on again. It has no right to delete anything.
data "aws_iam_policy_document" "gate" {
  statement {
    sid       = "ReadTotalsAndTheSwitch"
    actions   = ["dynamodb:GetItem", "dynamodb:ConditionCheckItem"]
    resources = [aws_dynamodb_table.ledger.arn]
  }
  statement {
    sid       = "BookAndSettle"
    actions   = ["dynamodb:PutItem", "dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.ledger.arn]
    condition {
      test     = "ForAllValues:StringLike"
      variable = "dynamodb:LeadingKeys"
      values   = ["day#*", "month#*", "call#*", "visitor#*"]
    }
    condition {
      test     = "Null"
      variable = "dynamodb:LeadingKeys" # "for all values" is also true when there are none
      values   = ["false"]
    }
  }
}

output "table" { value = aws_dynamodb_table.ledger.name }
output "gate_policy" { value = data.aws_iam_policy_document.gate.json }

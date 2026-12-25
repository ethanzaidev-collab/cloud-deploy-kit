terraform {
  required_version = ">= 1.12.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.75"
    }
  }
}


# Copies of the audit log. It holds questions as visitors typed them, so it is kept for a week and
# no longer, and the site may add to it but neither read nor delete.

variable "name" { type = string }
variable "account" { type = string }

resource "aws_s3_bucket" "archive" {
  #checkov:skip=CKV_AWS_18:Access logs would need a second bucket and hold more about visitors, not less.
  #checkov:skip=CKV_AWS_144:A second region is out of proportion for logs that live for a week.
  #checkov:skip=CKV2_AWS_62:Nothing needs to react to a new object.
  #checkov:skip=CKV_AWS_145:The default encryption is enough here and costs nothing.
  bucket        = "${var.name}-archive-${var.account}"
  force_destroy = true # part of tearing the demo down
}

resource "aws_s3_bucket_versioning" "archive" {
  bucket = aws_s3_bucket.archive.id
  versioning_configuration {
    status = "Enabled" # an overwritten copy can still be brought back
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "archive" {
  bucket = aws_s3_bucket.archive.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "archive" {
  bucket                  = aws_s3_bucket.archive.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "archive" {
  bucket = aws_s3_bucket.archive.id
  rule {
    id     = "one-week"
    status = "Enabled"
    filter {}
    expiration {
      days = 7
    }
    noncurrent_version_expiration {
      noncurrent_days = 1
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
}

resource "aws_s3_bucket_policy" "archive" {
  bucket = aws_s3_bucket.archive.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "OnlyOverTls"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [aws_s3_bucket.archive.arn, "${aws_s3_bucket.archive.arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
  depends_on = [aws_s3_bucket_public_access_block.archive]
}

data "aws_iam_policy_document" "write" {
  statement {
    sid       = "AddCopiesOfTheAuditLog"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.archive.arn}/audit/*"]
  }
}

output "bucket" { value = aws_s3_bucket.archive.id }
output "write_policy" { value = data.aws_iam_policy_document.write.json }

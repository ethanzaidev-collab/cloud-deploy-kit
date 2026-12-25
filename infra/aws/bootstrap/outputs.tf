output "state_bucket" {
  value = aws_s3_bucket.state.id
}

output "state_key" {
  value = aws_kms_key.state.arn
}

output "registry" {
  value = split("/", aws_ecr_repository.image["app"].repository_url)[0]
}

output "release_role" {
  description = "Goes into the repository's variable AWS_RELEASE_ROLE. It is not a secret."
  value       = aws_iam_role.release.arn
}

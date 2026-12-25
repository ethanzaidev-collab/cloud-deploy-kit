output "url" {
  value = local.site_url
}

output "cluster" {
  value = aws_ecs_cluster.this.name
}

output "ledger_table" {
  value = module.ledger.table
}

output "archive_bucket" {
  value = module.archive.bucket
}

output "model_key_secret" {
  value = aws_secretsmanager_secret.model_key.name
}

output "dashboard" {
  value = module.monitoring.dashboard_url
}

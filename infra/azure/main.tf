provider "azurerm" {
  subscription_id     = var.subscription_id
  storage_use_azuread = true
  features {}
}

data "azurerm_client_config" "me" {}

locals {
  tags     = { project = var.name }
  image    = { for part in ["app", "edge", "archive", "gate"] : part => "${azurerm_container_registry.this.login_server}/${var.name}/${part}:${var.image_tag}" }
  host     = "${var.name}-web.${azurerm_container_app_environment.this.default_domain}"
  gate_url = "http://${var.name}-gate"
}

resource "azurerm_resource_group" "this" {
  name     = var.name
  location = var.location
  tags     = local.tags
}

# --- who may do what -------------------------------------------------------------------------------

# One identity per service, as on AWS: the site cannot read the key or the ledger, the gate cannot
# write to the archive. The third belongs to the release workflow.
resource "azurerm_user_assigned_identity" "part" {
  for_each            = toset(["web", "gate", "release"])
  name                = "${var.name}-${each.key}"
  resource_group_name = azurerm_resource_group.this.name
  location            = azurerm_resource_group.this.location
  tags                = local.tags
}

resource "azurerm_federated_identity_credential" "github" {
  name                      = "github-production"
  user_assigned_identity_id = azurerm_user_assigned_identity.part["release"].id
  issuer                    = "https://token.actions.githubusercontent.com"
  audience                  = ["api://AzureADTokenExchange"]
  subject                   = var.github_subject
}

resource "azurerm_role_assignment" "this" {
  for_each = {
    web_pulls_images    = { who = "web", role = "AcrPull", scope = azurerm_container_registry.this.id }
    gate_pulls_images   = { who = "gate", role = "AcrPull", scope = azurerm_container_registry.this.id }
    web_adds_to_archive = { who = "web", role = "Storage Blob Data Contributor", scope = azurerm_storage_container.audit.id }
    gate_reads_its_key  = { who = "gate", role = "Key Vault Secrets User", scope = azurerm_key_vault.this.id }
    release_pushes      = { who = "release", role = "AcrPush", scope = azurerm_container_registry.this.id }
    release_web         = { who = "release", role = "Container Apps Contributor", scope = azurerm_container_app.web.id }
    release_gate        = { who = "release", role = "Container Apps Contributor", scope = azurerm_container_app.gate.id }
  }
  scope                = each.value.scope
  role_definition_name = each.value.role
  principal_id         = azurerm_user_assigned_identity.part[each.value.who].principal_id
  principal_type       = "ServicePrincipal"
}

# --- images ----------------------------------------------------------------------------------------

resource "azurerm_container_registry" "this" {
  #checkov:skip=CKV_AZURE_139:Private networking needs the premium tier, which costs far more than this demo should.
  #checkov:skip=CKV_AZURE_163:As above.
  #checkov:skip=CKV_AZURE_164:As above; the pipeline releases by commit and scans before it pushes.
  #checkov:skip=CKV_AZURE_165:As above.
  #checkov:skip=CKV_AZURE_166:As above.
  #checkov:skip=CKV_AZURE_167:As above.
  #checkov:skip=CKV_AZURE_233:As above.
  #checkov:skip=CKV_AZURE_237:As above.
  name                = var.short_name
  resource_group_name = azurerm_resource_group.this.name
  location            = azurerm_resource_group.this.location
  sku                 = "Basic"
  admin_enabled       = false
  tags                = local.tags
}

# --- the model key ---------------------------------------------------------------------------------

# As on AWS, the code makes the place and a person stores the value, so that it is in no state.
resource "azurerm_key_vault" "this" {
  #checkov:skip=CKV_AZURE_189:The container environment has no fixed address without a paid network plan. Reading needs the gate's identity.
  #checkov:skip=CKV_AZURE_109:As above.
  #checkov:skip=CKV2_AZURE_32:As above.
  #checkov:skip=CKV_AZURE_110:Purge protection would block a second set-up under the same name for a week.
  #checkov:skip=CKV_AZURE_42:As above; the only secret can be created again at the provider.
  name                       = var.short_name
  resource_group_name        = azurerm_resource_group.this.name
  location                   = azurerm_resource_group.this.location
  tenant_id                  = data.azurerm_client_config.me.tenant_id
  sku_name                   = "standard"
  rbac_authorization_enabled = true
  soft_delete_retention_days = 7
  tags                       = local.tags
}

# --- the ledger ------------------------------------------------------------------------------------

# Serverless, billed per request. The gate signs in with its identity; keys are switched off.
resource "azurerm_cosmosdb_account" "ledger" {
  #checkov:skip=CKV_AZURE_100:Holds amounts and random ids; the default encryption is enough.
  #checkov:skip=CKV_AZURE_99:See the key vault: no fixed address without a paid network plan.
  #checkov:skip=CKV_AZURE_101:As above.
  name                               = "${var.name}-ledger"
  resource_group_name                = azurerm_resource_group.this.name
  location                           = azurerm_resource_group.this.location
  offer_type                         = "Standard"
  local_authentication_enabled       = false
  access_key_metadata_writes_enabled = false
  minimal_tls_version                = "Tls12"
  tags                               = local.tags

  capabilities {
    name = "EnableServerless"
  }
  consistency_policy {
    consistency_level = "Strong" # a stale total would let a call through
  }
  geo_location {
    location          = azurerm_resource_group.this.location
    failover_priority = 0
  }
  backup {
    type = "Continuous"
    tier = "Continuous7Days"
  }
}

resource "azurerm_cosmosdb_sql_database" "ledger" {
  name                = "ledger"
  resource_group_name = azurerm_resource_group.this.name
  account_name        = azurerm_cosmosdb_account.ledger.name
}

resource "azurerm_cosmosdb_sql_container" "ledger" {
  name                = "ledger"
  resource_group_name = azurerm_resource_group.this.name
  account_name        = azurerm_cosmosdb_account.ledger.name
  database_name       = azurerm_cosmosdb_sql_database.ledger.name
  # One partition for everything: only rows of one partition can change together in one step.
  partition_key_paths = ["/book"]
  default_ttl         = -1 # nothing expires unless a row says so
}

resource "azurerm_cosmosdb_sql_role_assignment" "gate" {
  resource_group_name = azurerm_resource_group.this.name
  account_name        = azurerm_cosmosdb_account.ledger.name
  role_definition_id  = "${azurerm_cosmosdb_account.ledger.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000002" # built in: read and write data
  principal_id        = azurerm_user_assigned_identity.part["gate"].principal_id
  scope               = "${azurerm_cosmosdb_account.ledger.id}/dbs/${azurerm_cosmosdb_sql_database.ledger.name}/colls/${azurerm_cosmosdb_sql_container.ledger.name}"
}

# --- the archive of the audit log --------------------------------------------------------------------

resource "azurerm_storage_account" "archive" {
  #checkov:skip=CKV_AZURE_206:Copies in a second region are out of proportion for logs that live for a week.
  #checkov:skip=CKV_AZURE_35:See the key vault: no fixed address without a paid network plan. Access needs an identity.
  #checkov:skip=CKV_AZURE_59:As above.
  #checkov:skip=CKV2_AZURE_33:As above.
  #checkov:skip=CKV2_AZURE_1:The default encryption is enough here.
  #checkov:skip=CKV_AZURE_33:No queue is used.
  #checkov:skip=CKV2_AZURE_21:Reads are recorded by nobody because nobody but the owner can read.
  name                            = "${var.short_name}log"
  resource_group_name             = azurerm_resource_group.this.name
  location                        = azurerm_resource_group.this.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  allow_nested_items_to_be_public = false
  shared_access_key_enabled       = false
  local_user_enabled              = false
  tags                            = local.tags

  sas_policy {
    expiration_period = "01.00:00:00"
  }
  blob_properties {
    versioning_enabled = true
    delete_retention_policy {
      days = 7
    }
    container_delete_retention_policy {
      days = 7
    }
  }
}

resource "azurerm_storage_container" "audit" {
  #checkov:skip=CKV2_AZURE_21:See the storage account.
  name                  = "audit"
  storage_account_id    = azurerm_storage_account.archive.id
  container_access_type = "private"
}

resource "azurerm_storage_management_policy" "archive" {
  storage_account_id = azurerm_storage_account.archive.id
  rule {
    name    = "one-week"
    enabled = true
    filters {
      blob_types = ["blockBlob"]
    }
    actions {
      base_blob {
        delete_after_days_since_modification_greater_than = 7
      }
      version {
        delete_after_days_since_creation = 1
      }
    }
  }
}

# --- the services ------------------------------------------------------------------------------------

resource "azurerm_log_analytics_workspace" "this" {
  name                = var.name
  resource_group_name = azurerm_resource_group.this.name
  location            = azurerm_resource_group.this.location
  sku                 = "PerGB2018"
  retention_in_days   = 30
  tags                = local.tags
}

# The environment brings the load balancer, HTTPS and a certificate for its own domain.
resource "azurerm_container_app_environment" "this" {
  name                       = var.name
  resource_group_name        = azurerm_resource_group.this.name
  location                   = azurerm_resource_group.this.location
  logs_destination           = "log-analytics"
  log_analytics_workspace_id = azurerm_log_analytics_workspace.this.id
  tags                       = local.tags
}

resource "azurerm_container_app" "web" {
  name                         = "${var.name}-web"
  resource_group_name          = azurerm_resource_group.this.name
  container_app_environment_id = azurerm_container_app_environment.this.id
  revision_mode                = "Single" # a new version gets visitors only when it is ready; otherwise the old one stays
  tags                         = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.part["web"].id]
  }
  registry {
    server   = azurerm_container_registry.this.login_server
    identity = azurerm_user_assigned_identity.part["web"].id
  }
  ingress {
    external_enabled           = true
    allow_insecure_connections = false
    target_port                = 8000
    transport                  = "auto"
    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }
  template {
    min_replicas = 1 # zero would be cheaper still, but the first visitor would wait
    max_replicas = 1 # a conversation lives in one task's memory
    volume {
      name         = "audit"
      storage_type = "EmptyDir"
    }
    container {
      name   = "app"
      image  = local.image.app
      cpu    = 0.25
      memory = "0.5Gi"
      env {
        name  = "ANTHROPIC_BASE_URL"
        value = local.gate_url
      }
      env {
        name  = "ANTHROPIC_MODEL"
        value = var.model
      }
      volume_mounts {
        name = "audit"
        path = "/var/audit"
      }
    }
    container {
      name   = "edge"
      image  = local.image.edge
      cpu    = 0.25
      memory = "0.5Gi"
      dynamic "env" {
        for_each = {
          EDGE_PUBLIC_ORIGIN   = "https://${local.host}"
          EDGE_APP_HOST        = "127.0.0.1"
          EDGE_GATE_URL        = local.gate_url
          EDGE_CLIENT_HEADER   = "X-Forwarded-For"
          EDGE_TRUSTED_PROXIES = "100.100.0.0/16"
        }
        content {
          name  = env.key
          value = env.value
        }
      }
      readiness_probe {
        transport = "HTTP"
        port      = 8000
        path      = "/readyz"
      }
      liveness_probe {
        transport = "HTTP"
        port      = 8000
        path      = "/healthz"
      }
    }
    container {
      name   = "archive"
      image  = local.image.archive
      cpu    = 0.25
      memory = "0.5Gi"
      dynamic "env" {
        for_each = {
          ARCHIVE_BLOB_CONTAINER = "${azurerm_storage_account.archive.primary_blob_endpoint}${azurerm_storage_container.audit.name}"
          AZURE_CLIENT_ID        = azurerm_user_assigned_identity.part["web"].client_id
        }
        content {
          name  = env.key
          value = env.value
        }
      }
      volume_mounts {
        name = "audit"
        path = "/var/audit"
      }
    }
  }
}

resource "azurerm_container_app" "gate" {
  name                         = "${var.name}-gate"
  resource_group_name          = azurerm_resource_group.this.name
  container_app_environment_id = azurerm_container_app_environment.this.id
  revision_mode                = "Single"
  tags                         = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.part["gate"].id]
  }
  registry {
    server   = azurerm_container_registry.this.login_server
    identity = azurerm_user_assigned_identity.part["gate"].id
  }
  dynamic "secret" {
    for_each = var.use_model ? [1] : []
    content {
      name                = "model-key"
      key_vault_secret_id = "${azurerm_key_vault.this.vault_uri}secrets/model-key"
      identity            = azurerm_user_assigned_identity.part["gate"].id
    }
  }
  ingress {
    external_enabled           = false # only from inside the environment
    allow_insecure_connections = true  # plain HTTP between the two services, inside
    target_port                = 8080
    transport                  = "http"
    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }
  template {
    min_replicas = 1
    max_replicas = 1
    container {
      name   = "gate"
      image  = local.image.gate
      cpu    = 0.25
      memory = "0.5Gi"
      dynamic "env" {
        for_each = {
          GATE_MODE              = var.use_model ? "auto" : "offline"
          GATE_MODELS            = var.model
          GATE_DAILY_LIMIT_USD   = tostring(var.daily_limit_usd)
          GATE_MONTHLY_LIMIT_USD = tostring(var.monthly_limit_usd)
          GATE_LEDGER            = "cosmos"
          GATE_LEDGER_ENDPOINT   = azurerm_cosmosdb_account.ledger.endpoint
          AZURE_CLIENT_ID        = azurerm_user_assigned_identity.part["gate"].client_id
        }
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = var.use_model ? [1] : []
        content {
          name        = "ANTHROPIC_API_KEY"
          secret_name = "model-key"
        }
      }
      readiness_probe {
        transport = "HTTP"
        port      = 8080
        path      = "/healthz"
      }
      liveness_probe {
        transport = "HTTP"
        port      = 8080
        path      = "/healthz"
      }
    }
  }
}

# --- alarms and the bill --------------------------------------------------------------------------------

resource "azurerm_monitor_action_group" "email" {
  name                = "${var.name}-alarms"
  resource_group_name = azurerm_resource_group.this.name
  short_name          = "kit-alarms"
  tags                = local.tags
  email_receiver {
    name          = "owner"
    email_address = var.alert_email
  }
}

resource "azurerm_monitor_scheduled_query_rules_alert_v2" "line" {
  for_each = {
    budget-used-up      = "line.event == 'answered_offline' and line.reason in ('daily_budget', 'monthly_budget')"
    money-problem       = "line.event in ('over_reservation', 'ledger_unreadable', 'reserve_failed', 'settle_failed')"
    model-not-answering = "line.event in ('upstream_refused', 'upstream_unreachable', 'upstream_failed')"
    audit-problem       = "line.event in ('audit_log_rewritten', 'audit_log_not_stored')"
  }
  name                    = "${var.name}-${each.key}"
  resource_group_name     = azurerm_resource_group.this.name
  location                = azurerm_resource_group.this.location
  scopes                  = [azurerm_log_analytics_workspace.this.id]
  severity                = 1
  evaluation_frequency    = "PT5M"
  window_duration         = "PT5M"
  auto_mitigation_enabled = true
  skip_query_validation   = true # the table appears with the first log line
  tags                    = local.tags
  criteria {
    query                   = "ContainerAppConsoleLogs_CL | extend line = parse_json(Log_s) | where ${each.value}"
    time_aggregation_method = "Count"
    operator                = "GreaterThan"
    threshold               = 0
    failing_periods {
      number_of_evaluation_periods             = 1
      minimum_failing_periods_to_trigger_alert = 1
    }
  }
  action {
    action_groups = [azurerm_monitor_action_group.email.id]
  }
}

resource "azurerm_consumption_budget_resource_group" "this" {
  name              = var.name
  resource_group_id = azurerm_resource_group.this.id
  amount            = var.cloud_budget
  time_grain        = "Monthly"
  time_period {
    start_date = var.budget_start
  }
  dynamic "notification" {
    for_each = toset([50, 80, 100])
    content {
      operator       = "GreaterThan"
      threshold      = notification.value
      threshold_type = "Actual"
      contact_emails = [var.alert_email]
    }
  }
}

output "url" {
  value = "https://${local.host}"
}

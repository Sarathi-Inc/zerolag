# Workers read a webhook's signing secret to sign its deliveries (ADR 0012 §7, #142).
path "webhooks/data/*" {
  capabilities = ["read"]
}

# Tenant deletion lists a tenant's webhook secrets and deletes every version of each.
path "webhooks/metadata/+/" {
  capabilities = ["list"]
}

path "webhooks/metadata/+/*" {
  capabilities = ["delete"]
}

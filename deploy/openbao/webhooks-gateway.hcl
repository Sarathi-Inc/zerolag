# The gateway writes each webhook's signing secret when it's registered, and deletes it
# when the webhook is (ADR 0012 §7, #142). It can't read them back.
path "webhooks/data/*" {
  capabilities = ["create", "update"]
}
path "webhooks/metadata/*" {
  capabilities = ["delete"]
}

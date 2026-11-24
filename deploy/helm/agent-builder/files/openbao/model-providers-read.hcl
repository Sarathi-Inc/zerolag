# The model proxy reads providers' API keys (ADR 0011), and nothing else (#231: it used
# the root token before).
path "model-providers/data/*" {
  capabilities = ["read"]
}

# What the gateway may do with connection secrets (ADR 0009 §5, amended for #216).
#
# Only one thing: write the API key a person types in, for a connection it has just
# made, at connections/<tenant>/<new connection>. `create` without `update` means it
# can't overwrite an existing secret (KV v2 checks whether the path exists), and with
# no `read` it can't read one back. OAuth sign-ins, refreshes and revocations run on
# workers, under connections-worker.
path "connections/data/+/*" {
  capabilities = ["create"]
}

# Never the deployment's OAuth clients.
path "connections/data/apps/*" {
  capabilities = ["deny"]
}

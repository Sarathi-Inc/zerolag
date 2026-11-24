# What a worker (and the connection service) may do in OpenBao (ADR 0009 §5, #99).
#
# Connection secrets live in the `connections` KV v2 mount:
#   connections/<tenant>/<connection>   a connection's credential
#   connections/apps/<connector_id>     the deployment's OAuth client (read only)
# The payload codec's key is its own policy, payload-codec (#231).
# Nothing else: no other mounts, no sys/ paths, no policy or token management.

path "connections/data/apps/*" {
  capabilities = ["read"]
}

# `+` below would also match `apps`: the OAuth clients can't be listed or deleted.
path "connections/metadata/apps/*" {
  capabilities = ["deny"]
}

path "connections/metadata/apps/" {
  capabilities = ["deny"]
}

path "connections/data/+/*" {
  capabilities = ["create", "read", "update"]
}

# Deleting a connection's secret removes every version and its metadata.
path "connections/metadata/+/*" {
  capabilities = ["read", "delete"]
}

# Tenant deletion lists a tenant's secrets to delete them all.
path "connections/metadata/+/" {
  capabilities = ["list"]
}

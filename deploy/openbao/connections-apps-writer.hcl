# What the install's OAuth-clients Job may do (#278): store the deployment's OAuth
# clients at connections/apps/<connector>, as `agent-connections oauth-apps` does.
#
# Write only: `create` and `update`, with no `read`, so it can replace a client but never
# read one back, and nothing outside apps/: no person's connection.
path "connections/data/apps/*" {
  capabilities = ["create", "update"]
}

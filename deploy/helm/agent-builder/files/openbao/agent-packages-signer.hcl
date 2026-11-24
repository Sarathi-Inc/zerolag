# The publisher's policy for signing agent packages (ADR 0010 §2, issue #112).
# cosign signs with the transit key `agent-packages` (openbao://agent-packages):
# it reads the public key and asks OpenBao to sign a digest. The private key is not
# exportable, so nothing here can read it, and no other key or path is reachable.
path "transit/keys/agent-packages" {
  capabilities = ["read"]
}
path "transit/sign/agent-packages" {
  capabilities = ["update"]
}
path "transit/sign/agent-packages/*" {
  capabilities = ["update"]
}

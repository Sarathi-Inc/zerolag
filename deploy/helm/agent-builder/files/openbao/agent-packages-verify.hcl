# Verifying agent packages (ADR 0010 §2, #235): the launcher and the gateway read the
# signing key's public half from OpenBao (openbao://agent-packages), so a deployment
# that makes its key here needn't copy it anywhere. Read only: it can't sign.
path "transit/keys/agent-packages" {
  capabilities = ["read"]
}

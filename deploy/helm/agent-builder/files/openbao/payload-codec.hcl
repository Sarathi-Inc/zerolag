# Encrypting workflow payloads with the `payload-codec` transit key (#57): the gateway
# and the workers. Split out of connections-worker (ADR 0017 §5, #231), so the gateway
# can have it without the connections' secrets.
path "transit/datakey/plaintext/payload-codec" {
  capabilities = ["update"]
}

path "transit/decrypt/payload-codec" {
  capabilities = ["update"]
}

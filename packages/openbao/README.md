# agent-openbao

How a service gets the OpenBao token it presents on each request ([ADR 0017](../../docs/adr/0017-deployment-profiles.md) §5, #231). It's standard library only, so every service can use it.

```python
from agent_openbao import token_source

tokens = token_source()  # from the environment; None if OpenBao isn't configured
headers = {"X-Vault-Token": tokens()}
```

| Setting | Means |
| --- | --- |
| `OPENBAO_K8S_ROLE` | Log in with the pod's ServiceAccount token, as this role (Kubernetes auth). The token is renewed before it expires |
| `OPENBAO_K8S_MOUNT` | Where the auth method is mounted (default `kubernetes`) |
| `OPENBAO_K8S_TOKEN_FILE` | The projected ServiceAccount token (default `/var/run/secrets/openbao/token`) |
| `OPENBAO_TOKEN_FILE` | A token in a file: the compose stack's per-service tokens |
| `OPENBAO_TOKEN` | A token in the environment (development) |

The first of these that's set wins.

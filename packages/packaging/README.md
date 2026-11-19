# agent-packaging

One signed, reproducible OCI image per published agent version ([ADR 0010](../../docs/adr/0010-agent-packages-and-sandboxes.md) §1-2, #112).

A package is the sandbox runtime image (the base, pinned by digest) plus one layer under `/agent/`:

| Path | |
| --- | --- |
| `agent/spec.json` | The published spec, canonical JSON. Its SHA-256 is the spec digest. |
| `agent/catalog/<id>/<version>.json` | The catalog entries the spec uses, as resolved |
| `agent/pieces.lock`, `agent/pieces/*.cjs` | The piece bundles its connectors use, with their lock entries |
| `agent/sbom.cdx.json` | A CycloneDX SBOM of all of it, including what's inside each bundle |
| `agent/package.json` | The index: agent ID, version, spec digest, base, and each file's SHA-256 |

Never inside: customer data, credentials, connections, memory, run state. Only a spec that passes **strict** validation can be packaged.

**Reproducible:** the same spec, catalog, bundles and base give the same image digest. The agent layer is an uncompressed tar with sorted entries, root ownership, fixed modes and the Unix epoch as every time. It isn't gzipped, because gzip's bytes depend on the zlib build. Manifests and configs are canonical JSON.

**Immutable versions:** the version is the tag, and a tag never moves. Pushing different content under a published version fails.

## Signing and verification

Packages are signed with [cosign](https://github.com/sigstore/cosign) (Apache-2.0), a pinned binary checked against its SHA-256 (`tools.py`).

- **The key stays in OpenBao.** It's a transit key (`openbao://agent-packages`, ECDSA P-256, not exportable). Only the publisher's token may sign with it: see [`deploy/openbao/agent-packages-signer.hcl`](../../deploy/openbao/agent-packages-signer.hcl).
- **No public services.** cosign runs with an offline signing config (no transparency log, no timestamp authority, no Fulcio) and an empty TUF root, so nothing is fetched from public Sigstore. Verification skips the log, since there is none.
- **What gets signed:** the image digest, plus the SBOM as a cosign CycloneDX attestation. Both are stored as OCI 1.1 referrers.
- **Verification happens before use** (acceptance #36). It checks the signature and the SBOM attestation for that exact digest, against the public key. It then opens the package, checking every file against the index and the spec against the manifest's spec digest. Inside the sandbox, the piece host checks each bundle's SHA-256 against the lock entries, as before.

```bash
uv run agent-package tools fetch                      # cosign, verified
export BAO_ADDR=http://127.0.0.1:8200 BAO_TOKEN=...   # a token with the signer policy
uv run agent-package public-key > package.pub
uv run agent-package build examples/issue-escalation.yaml \
    --base 127.0.0.1:5050/agent-builder/sandbox-runtime@sha256:... \
    --to 127.0.0.1:5050/agents/issue-escalation --push --sign
uv run agent-package verify 127.0.0.1:5050/agents/issue-escalation@sha256:... --key package.pub
```

The registry is any OCI 1.1 registry. The reference setup is [Zot](https://github.com/project-zot/zot) (Apache-2.0), in `deploy/compose`. The client in `registry.py` speaks the OCI distribution API: blobs and manifests by digest, cross-repository mounts, and Basic or Bearer token authentication.

# Security Policy

Agent Builder is designed around strict tenant isolation, sandboxed execution and credential brokering. We take reports about weaknesses in those boundaries seriously.

## Supported versions

The project is pre-alpha and no release is supported yet. Security fixes land on `main`.

## Reporting a vulnerability

**Do not open a public issue, discussion or pull request for a security problem.**

Report it privately through GitHub's [private vulnerability reporting](https://github.com/Sarathi-Inc/agent-builder/security/advisories/new) for this repository.

Please include:

- A description of the issue and its impact
- Steps to reproduce, or a proof of concept
- Affected component, commit or version
- Any suggested mitigation

We aim to acknowledge reports within 3 business days and to agree on a disclosure timeline with you. We will credit reporters who want to be credited.

## Areas of particular interest

- Cross-tenant access to runs, memory, knowledge, connections or artifacts
- Sandbox escape, or network egress that bypasses the allowlisting proxy (SSRF, metadata endpoints, DNS rebinding)
- Credential or token leakage into prompts, logs, traces or package images
- Caller-supplied identity, tenant or budget fields that override trusted context
- Billing or reservation bypass, including double-spend across parallel operations
- Prompt-injection paths that cause unauthorised connector actions

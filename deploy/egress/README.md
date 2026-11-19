# The egress proxy

A sandbox's only way out ([ADR 0010](../../docs/adr/0010-agent-packages-and-sandboxes.md) §6, #114). The sandbox launcher ([`packages/sandbox`](../../packages/sandbox/)) starts one next to each sandbox.

It is [Smokescreen](https://github.com/stripe/smokescreen) (Stripe, MIT) v0.1.0, **unmodified**, used as a library the way its README describes. `main.go` configures it for one sandbox:

| Setting | |
| --- | --- |
| `EGRESS_ALLOW` | The sandbox's hosts, comma-separated: its package's catalog egress hosts. `*.example.com` covers subdomains, not `example.com`. Anything that isn't a hostname is an error. Empty allows nothing. |
| `EGRESS_DENY_RANGES` | CIDRs to refuse beyond the built-in ones, such as the platform's own public addresses. |
| `EGRESS_SANDBOX_ID`, `EGRESS_TENANT_ID`, `EGRESS_EXECUTION_ID` | Put on every log line. |
| `EGRESS_LISTEN` | The name (or address) to listen on. The default is `egress`: its alias on the sandbox's network, so it never listens on the egress network. |

What it refuses:
- **Any host not on the list.** Smokescreen's `open` and `report` policies are turned off.
- **Anything but HTTPS:** only a CONNECT to port 443 gets through. Plain HTTP proxying, other ports and client-chosen upstream proxies (`X-Upstream-Https-Proxy`) are refused. Smokescreen has no setting for this, so `main.go` adds it.
- **Internal addresses, after DNS resolution.** Smokescreen refuses:
  - private, loopback, link-local (so 169.254.169.254) and unique-local (so fd00:ec2::254) addresses;
  - CGNAT addresses, and IPv6 addresses that embed IPv4 ones;
  - itself.

  We add 0.0.0.0/8, 192.0.0.0/24, 198.18.0.0/15, 240.0.0.0/4 and 64:ff9b:1::/48. It connects to the address it checked, so a name that rebinds can't swap it.

Each decision is logged as JSON: the requested host, the decision and its reason, and the sandbox's IDs. Every line is a JSON object with those IDs. goproxy (inside Smokescreen) writes plain-text warnings, such as a client that hung up, and the wrapper logs each of them as an entry with `"source": "goproxy"`. Request contents never appear: it doesn't intercept TLS, so it never sees them.

```sh
docker build -f deploy/egress/Dockerfile -t agent-builder-egress:dev .   # from the repository root; runs the tests
cd deploy/egress && go test ./...
```

The image is the static binary on `scratch`, about 13 MB, run as user 65532. Its dependencies are pinned in `go.sum`. Their licences:
- MIT, BSD-3-Clause and Apache-2.0 for most;
- MPL-2.0 for `hashicorp/golang-lru`, used unmodified.

CI scans the image with Trivy.

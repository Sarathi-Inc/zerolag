"""Store a provider's OAuth client for the deployment (ADR 0009 §5, #216).

    uv run agent-connections oauth-app gmail --client-id 1234.apps.googleusercontent.com

Asks for the client secret (it's never a flag, so it stays out of shell history), and
writes both to OpenBao at connections/apps/<connector>, where workers read them to
start and finish sign-ins. The provider must list the deployment's callback page as a
redirect URI: CONNECTIONS_REDIRECT_URI (locally http://localhost:3000/connections/callback).

    OPENBAO_ADDR   default http://127.0.0.1:8200
    OPENBAO_TOKEN  a token that may write connections/apps/* (an operator's)

At install (#278), the Helm chart's Job stores every client in a mounted Secret instead:

    agent-connections oauth-apps --from /etc/agent-builder/oauth-clients

Each `<connector>.client-id` file is a client, with its `<connector>.client-secret` (none:
a public client). It logs in as OPENBAO_K8S_ROLE, or with OPENBAO_TOKEN, and refuses a
connector the catalog (CONNECTOR_CATALOG) doesn't sign in to with OAuth, before storing any.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys
from pathlib import Path

from .oauth import OAuthApp, SecretOAuthApps
from .secrets import OpenBaoKV


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-connections", description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    app = commands.add_parser("oauth-app", help="store a connector's OAuth client")
    app.add_argument("connector", help="the catalog connector, e.g. gmail")
    app.add_argument("--client-id", required=True)
    app.add_argument("--public", action="store_true", help="a public client: no secret (PKCE only)")
    many = commands.add_parser("oauth-apps", help="store every OAuth client in a directory")
    many.add_argument(
        "--from",
        dest="source",
        required=True,
        type=Path,
        help="a directory of <connector>.client-id (and .client-secret) files",
    )
    many.add_argument("--catalog", default=os.environ.get("CONNECTOR_CATALOG",
                                                          "connectors/catalog"))  # fmt: skip
    args = parser.parse_args(argv)
    if args.command == "oauth-apps":
        return _from_directory(args.source, args.catalog)

    token = os.environ.get("OPENBAO_TOKEN")
    if not token:
        print("set OPENBAO_TOKEN to a token that may write connections/apps/*", file=sys.stderr)
        return 2
    secret = None if args.public else getpass.getpass(f"{args.connector} client secret: ")
    if not args.public and not secret:
        print("no client secret given (use --public for a client without one)", file=sys.stderr)
        return 2
    store = OpenBaoKV(os.environ.get("OPENBAO_ADDR", "http://127.0.0.1:8200"), token)
    asyncio.run(SecretOAuthApps(store).put(args.connector, OAuthApp(args.client_id, secret)))
    print(f"stored the OAuth client for {args.connector} (connections/apps/{args.connector})")
    return 0


ID, SECRET = ".client-id", ".client-secret"


def _from_directory(source: Path, catalog_dirs: str) -> int:
    from agent_openbao import OpenBaoAuthError, token_source
    from agent_spec.catalog import load_catalog

    from .secrets import SecretStoreError

    if not source.is_dir():
        print(f"{source} isn't a directory", file=sys.stderr)
        return 2
    names = sorted(p.name for p in source.iterdir() if not p.name.startswith("."))
    ids = [n.removesuffix(ID) for n in names if n.endswith(ID)]
    stray = [n for n in names if not n.endswith(ID)
             and not (n.endswith(SECRET) and n.removesuffix(SECRET) in ids)]  # fmt: skip
    catalog = load_catalog(*catalog_dirs.split(","))
    oauth = {e.connector_id for e in catalog if e.auth == "oauth2"}
    unknown = [c for c in ids if c not in oauth]
    problems = [f"{n}: not <connector>{ID} or the {SECRET} of one" for n in stray] + [
        f"{c}: not a connector that signs in with OAuth ({', '.join(sorted(oauth))})"
        for c in unknown
    ]
    apps = {}
    for connector in ids:
        client_id = (source / f"{connector}{ID}").read_text().strip()
        secret_file = source / f"{connector}{SECRET}"
        secret = secret_file.read_text().strip() if secret_file.exists() else None
        if not client_id:
            problems.append(f"{connector}: its client ID is empty")
        elif secret_file.exists() and not secret:
            problems.append(
                f"{connector}: its client secret is empty (leave the file out for a public client)"
            )
        apps[connector] = OAuthApp(client_id, secret)
    if problems:
        print("stored nothing:\n  " + "\n  ".join(problems), file=sys.stderr)
        return 2
    if not apps:
        print(f"no OAuth clients in {source}: nothing to store")
        return 0
    try:
        token = token_source(address=os.environ.get("OPENBAO_ADDR", "http://127.0.0.1:8200"))
        if token is None:
            print("set OPENBAO_K8S_ROLE or OPENBAO_TOKEN", file=sys.stderr)
            return 2
        store = SecretOAuthApps(
            OpenBaoKV(os.environ.get("OPENBAO_ADDR", "http://127.0.0.1:8200"), token)
        )
        for connector, app in apps.items():
            asyncio.run(store.put(connector, app))
            kind = "public" if app.client_secret is None else "with its secret"
            print(f"stored the OAuth client for {connector}, {kind} (connections/apps/{connector})")
    except (OpenBaoAuthError, SecretStoreError) as exc:
        print(f"couldn't store the OAuth clients: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

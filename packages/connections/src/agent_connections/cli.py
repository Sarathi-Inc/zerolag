"""Store a provider's OAuth client for the deployment (ADR 0009 §5, #216).

    uv run agent-connections oauth-app gmail --client-id 1234.apps.googleusercontent.com

Asks for the client secret (it's never a flag, so it stays out of shell history), and
writes both to OpenBao at connections/apps/<connector>, where workers read them to
start and finish sign-ins. The provider must list the deployment's callback page as a
redirect URI: CONNECTIONS_REDIRECT_URI (locally http://localhost:3000/connections/callback).

    OPENBAO_ADDR   default http://127.0.0.1:8200
    OPENBAO_TOKEN  a token that may write connections/apps/* (an operator's)
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys

from .oauth import OAuthApp, SecretOAuthApps
from .secrets import OpenBaoKV


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent-connections", description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    app = commands.add_parser("oauth-app", help="store a connector's OAuth client")
    app.add_argument("connector", help="the catalog connector, e.g. gmail")
    app.add_argument("--client-id", required=True)
    app.add_argument("--public", action="store_true", help="a public client: no secret (PKCE only)")
    args = parser.parse_args(argv)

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


if __name__ == "__main__":
    sys.exit(main())

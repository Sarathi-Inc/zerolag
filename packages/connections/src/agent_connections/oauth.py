"""OAuth2 authorisation code with PKCE, token refresh and revocation (RFC 6749, 7636, 7009).

The provider's endpoints come from the connector's catalog entry (`oauth2`). The
deployment's client ID and secret are configuration, kept in OpenBao under
`apps/<connector_id>`.

Errors are split by what the caller should do:

* `OAuthUnauthorized`: the provider refused the grant (`invalid_grant`, 400/401).
  Retrying won't help; the connection needs the user to authorise it again.
* `OAuthUnavailable`: the provider couldn't be reached or failed (5xx, timeout,
  malformed reply). Retry later; the connection is fine.

Messages never include tokens, codes or client secrets.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Protocol

from agent_spec.catalog import OAuth2Config, TokenAuth

from .secrets import SecretStore, secret_path


class OAuthError(Exception):
    """An OAuth exchange failed."""


class OAuthUnauthorized(OAuthError):
    """The provider refused the grant: the user must authorise again."""


class OAuthUnavailable(OAuthError):
    """The provider couldn't be reached or failed on its side: retry later."""


class OAuthAppMissing(OAuthError):
    """The deployment has no OAuth client configured for this connector."""


# --- PKCE ------------------------------------------------------------------------------------


def new_verifier() -> str:
    """A PKCE code verifier: 64 URL-safe characters (RFC 7636 allows 43-128)."""
    return secrets.token_urlsafe(48)


def challenge_of(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def new_state() -> str:
    return secrets.token_urlsafe(32)


def state_hash(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


# --- the deployment's OAuth clients ------------------------------------------------------------


@dataclass(frozen=True)
class OAuthApp:
    client_id: str
    client_secret: str | None = field(default=None, repr=False)


class OAuthApps(Protocol):
    async def get(self, connector_id: str) -> OAuthApp: ...


class SecretOAuthApps:
    """OAuth clients from the secret store, at `apps/<connector_id>`."""

    def __init__(self, secrets: SecretStore) -> None:
        self.secrets = secrets

    async def get(self, connector_id: str) -> OAuthApp:
        data = await self.secrets.read(secret_path("apps", connector_id))
        if not data or not data.get("client_id"):
            raise OAuthAppMissing(f"no OAuth client is configured for '{connector_id}'")
        return OAuthApp(data["client_id"], data.get("client_secret"))

    async def put(self, connector_id: str, app: OAuthApp) -> None:
        await self.secrets.write(
            secret_path("apps", connector_id),
            {"client_id": app.client_id, "client_secret": app.client_secret},
        )


# --- tokens ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Tokens:
    access_token: str = field(repr=False)
    refresh_token: str | None = field(default=None, repr=False)
    expires_at: float | None = None
    token_type: str = "Bearer"  # noqa: S105 - the scheme name, not a secret
    scopes: tuple[str, ...] | None = None  # as granted, if the provider says


def authorization_url(
    config: OAuth2Config,
    app: OAuthApp,
    *,
    redirect_uri: str,
    scopes: tuple[str, ...],
    state: str,
    verifier: str | None,
) -> str:
    params = {
        "response_type": "code",
        "client_id": app.client_id,
        "redirect_uri": redirect_uri,
        "state": state,
        **config.authorize_params,
    }
    if scopes:
        params["scope"] = config.scope_separator.join(scopes)
    if config.pkce:
        if verifier is None:
            raise ValueError("PKCE needs a verifier")
        params["code_challenge"] = challenge_of(verifier)
        params["code_challenge_method"] = "S256"
    separator = "&" if urllib.parse.urlparse(config.authorization_url).query else "?"
    return config.authorization_url + separator + urllib.parse.urlencode(params)


class OAuthClient:
    """Talks to providers' token and revocation endpoints."""

    def __init__(self, *, timeout: float = 15.0, clock: Any = time.time) -> None:
        self.timeout = timeout
        self.clock = clock

    async def exchange_code(
        self,
        config: OAuth2Config,
        app: OAuthApp,
        *,
        code: str,
        redirect_uri: str,
        verifier: str | None,
    ) -> Tokens:
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri}
        if config.pkce and verifier:
            form["code_verifier"] = verifier
        return self._tokens(await self._post(config, app, config.token_url, form), None)

    async def refresh(self, config: OAuth2Config, app: OAuthApp, refresh_token: str) -> Tokens:
        form = {"grant_type": "refresh_token", "refresh_token": refresh_token}
        # A provider that doesn't rotate refresh tokens keeps the old one valid.
        return self._tokens(await self._post(config, app, config.token_url, form), refresh_token)

    async def revoke(self, config: OAuth2Config, app: OAuthApp, token: str, hint: str) -> bool:
        """Revoke at the provider, if it supports it. True if it accepted."""
        if not config.revocation_url:
            return False
        await self._post(
            config, app, config.revocation_url, {"token": token, "token_type_hint": hint}
        )
        return True

    def _tokens(self, body: dict[str, Any], previous_refresh: str | None) -> Tokens:
        access = body.get("access_token")
        if not isinstance(access, str) or not access:
            raise OAuthUnavailable("the token response has no access_token")
        expires_in = body.get("expires_in")
        try:
            expires_at = None if expires_in is None else self.clock() + float(expires_in)
        except (TypeError, ValueError):
            raise OAuthUnavailable("the token response has an invalid expires_in") from None
        scope = body.get("scope")
        return Tokens(
            access_token=access,
            refresh_token=body.get("refresh_token") or previous_refresh,
            expires_at=expires_at,
            token_type=str(body.get("token_type") or "Bearer"),
            scopes=tuple(scope.replace(",", " ").split()) if isinstance(scope, str) else None,
        )

    async def _post(
        self, config: OAuth2Config, app: OAuthApp, url: str, form: dict[str, str]
    ) -> dict[str, Any]:
        headers = {"Accept": "application/json"}
        form = dict(form)
        if config.token_auth is TokenAuth.CLIENT_SECRET_BASIC and app.client_secret:
            pair = f"{urllib.parse.quote(app.client_id)}:{urllib.parse.quote(app.client_secret)}"
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
        else:
            form["client_id"] = app.client_id
            if config.token_auth is TokenAuth.CLIENT_SECRET_POST and app.client_secret:
                form["client_secret"] = app.client_secret
        return await asyncio.to_thread(self._send, url, form, headers)

    def _send(self, url: str, form: dict[str, str], headers: dict[str, str]) -> dict[str, Any]:
        request = urllib.request.Request(  # noqa: S310 - from the reviewed catalog
            url,
            data=urllib.parse.urlencode(form).encode(),
            headers={**headers, "Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        host = urllib.parse.urlparse(url).netloc
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                raw = response.read()
        except urllib.error.HTTPError as exc:
            error = _error_code(exc.read())
            if exc.code in (400, 401, 403) and error in (None, *_REFUSED):
                raise OAuthUnauthorized(
                    f"{host} refused the grant ({exc.code} {error or 'no error code'})"
                ) from None
            if exc.code == 400:
                # invalid_request, invalid_client, unsupported_grant_type: our side is wrong
                raise OAuthError(f"{host} rejected the request ({error})") from None
            raise OAuthUnavailable(f"{host} failed ({exc.code})") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise OAuthUnavailable(f"{host} unreachable: {getattr(exc, 'reason', exc)}") from None
        if not raw:
            return {}
        try:
            body = json.loads(raw)
        except ValueError:
            raise OAuthUnavailable(f"{host} returned a non-JSON reply") from None
        if not isinstance(body, dict):
            raise OAuthUnavailable(f"{host} returned an unexpected reply")
        # Slack and GitHub answer errors with 200 and an error field (Slack: ok: false).
        error = body.get("error")
        if isinstance(error, str) and error and not body.get("access_token"):
            if error in _REFUSED:
                raise OAuthUnauthorized(f"{host} refused the grant ({error})")
            raise OAuthError(f"{host} rejected the request ({error})")
        return body


_REFUSED = (
    "invalid_grant",
    "unauthorized_client",
    "access_denied",
    "invalid_token",
    # Provider-specific names for a code or refresh token that is no longer good.
    "bad_verification_code",  # GitHub
    "bad_refresh_token",  # GitHub
    "invalid_code",  # Slack
    "invalid_refresh_token",  # Slack
    "token_revoked",  # Slack
    "token_expired",  # Slack
)


def _error_code(raw: bytes) -> str | None:
    try:
        error = json.loads(raw).get("error")
    except (ValueError, AttributeError):
        return None
    return error if isinstance(error, str) else None

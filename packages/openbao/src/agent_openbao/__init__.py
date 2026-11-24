"""How a service gets the OpenBao token it presents (ADR 0017 §5, #231).

A **token source** is a callable returning the token to send now. A client calls it on
every request, so a token renewed in between is picked up, and calls `invalidate()` when
OpenBao answers 403 (the token was revoked or expired early), to log in again once.

- `KubernetesLogin`: the pod's projected ServiceAccount token, exchanged at
  `auth/<mount>/login` for an OpenBao token that carries only the role's policies.
  The ServiceAccount token is read at each login, as the kubelet rotates it. The
  OpenBao token is replaced before it expires (a minute early, or a tenth of its
  lifetime if that's shorter).
- `StaticToken`: a token in the environment or a file (development, compose).

Standard library only.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Protocol

DEFAULT_JWT = "/var/run/secrets/openbao/token"


class OpenBaoAuthError(Exception):
    """Logging in failed. The message is safe to log: it never holds a token."""


class TokenSource(Protocol):
    def __call__(self) -> str: ...

    def invalidate(self) -> None: ...


class StaticToken:
    def __init__(self, token: str) -> None:
        if not token:
            raise ValueError("an empty OpenBao token")
        self._token = token

    def __call__(self) -> str:
        return self._token

    def invalidate(self) -> None:
        return None  # nothing to renew

    def __repr__(self) -> str:
        return "StaticToken(…)"


class FileToken:
    """A token in a file (compose's per-service tokens): read again after a 403, so a
    token the setup re-issued (OpenBao's dev server restarted) is picked up."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._token: str | None = None

    def __call__(self) -> str:
        if self._token is None:
            try:
                self._token = Path(self.path).read_text().strip()
            except OSError as exc:
                raise OpenBaoAuthError(f"no OpenBao token at {self.path}: {exc}") from None
            if not self._token:
                raise OpenBaoAuthError(f"the OpenBao token file {self.path} is empty")
        return self._token

    def invalidate(self) -> None:
        self._token = None

    def __repr__(self) -> str:
        return f"FileToken({self.path!r})"


class KubernetesLogin:
    def __init__(
        self,
        address: str,
        role: str,
        *,
        mount: str = "kubernetes",
        jwt_path: str = DEFAULT_JWT,
        timeout: float = 10.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.address, self.role = address.rstrip("/"), role
        self.mount, self.jwt_path, self.timeout = mount.strip("/"), jwt_path, timeout
        self.clock = clock
        self._token: str | None = None
        self._renew_at = 0.0
        self._lock = threading.Lock()
        self.logins = 0

    def __call__(self) -> str:
        with self._lock:
            if self._token is None or self.clock() >= self._renew_at:
                self._login()
            assert self._token is not None  # noqa: S101 - set by _login
            return self._token

    def invalidate(self) -> None:
        with self._lock:
            self._token = None

    def _login(self) -> None:
        try:
            jwt = Path(self.jwt_path).read_text().strip()
        except OSError as exc:
            raise OpenBaoAuthError(f"no ServiceAccount token at {self.jwt_path}: {exc}") from None
        request = urllib.request.Request(  # noqa: S310 - the address is operator configuration
            f"{self.address}/v1/auth/{self.mount}/login",
            data=json.dumps({"role": self.role, "jwt": jwt}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as answer:  # noqa: S310
                auth = json.loads(answer.read())["auth"]
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:200]
            raise OpenBaoAuthError(
                f"OpenBao refused the login as role {self.role!r} ({exc.code}): {detail}"
            ) from None
        except (urllib.error.URLError, OSError, KeyError, ValueError) as exc:
            raise OpenBaoAuthError(f"OpenBao login failed: {type(exc).__name__}") from None
        lease = float(auth.get("lease_duration") or 0)
        self._token = auth["client_token"]
        self.logins += 1
        early = min(60.0, lease / 10) if lease else 0.0
        self._renew_at = self.clock() + lease - early if lease else float("inf")

    def __repr__(self) -> str:
        return f"KubernetesLogin(role={self.role!r}, mount={self.mount!r})"


def token_source(
    env: Mapping[str, str] | None = None, *, address: str | None = None
) -> TokenSource | None:
    """The source the environment asks for (see the README), or None if none is set."""
    env = os.environ if env is None else env
    address = address or env.get("OPENBAO_ADDR", "")
    if env.get("OPENBAO_K8S_ROLE"):
        if not address:
            raise ValueError("OPENBAO_K8S_ROLE needs OPENBAO_ADDR")
        return KubernetesLogin(
            address,
            env["OPENBAO_K8S_ROLE"],
            mount=env.get("OPENBAO_K8S_MOUNT", "kubernetes"),
            jwt_path=env.get("OPENBAO_K8S_TOKEN_FILE", DEFAULT_JWT),
        )
    if env.get("OPENBAO_TOKEN_FILE"):
        return FileToken(env["OPENBAO_TOKEN_FILE"])
    if env.get("OPENBAO_TOKEN"):
        return StaticToken(env["OPENBAO_TOKEN"])
    return None


def current(token: str | TokenSource) -> str:
    """A client's token now: a plain string, or what its source gives."""
    return token if isinstance(token, str) else token()


def renew(token: str | TokenSource) -> bool:
    """After a 403: drop a renewable source's token so the next request logs in again.
    True if there's something to retry with (a plain token: nothing to renew)."""
    if isinstance(token, str):
        return False
    token.invalidate()
    return isinstance(token, KubernetesLogin | FileToken)


__all__ = [
    "FileToken",
    "KubernetesLogin",
    "OpenBaoAuthError",
    "StaticToken",
    "TokenSource",
    "current",
    "renew",
    "token_source",
]

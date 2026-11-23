"""Connections and their credentials (ADR 0009 §5, #99)."""

from .oauth import (
    OAuthApp,
    OAuthAppMissing,
    OAuthClient,
    OAuthError,
    OAuthUnauthorized,
    OAuthUnavailable,
    SecretOAuthApps,
)
from .ops import ConnectionOpFailed, connection_dict, run_op
from .secrets import (
    InMemorySecretStore,
    OpenBaoKV,
    SecretStore,
    SecretStoreError,
    SecretStoreUnavailable,
)
from .service import (
    AuthorizationInvalid,
    Connection,
    ConnectionNotFound,
    ConnectionNotUsable,
    ConnectionService,
    ConnectionServiceError,
    Credential,
    InvalidConnection,
    NeedsReauth,
    NotPermitted,
    RefreshUnavailable,
)

__all__ = [
    "AuthorizationInvalid",
    "Connection",
    "ConnectionNotFound",
    "ConnectionNotUsable",
    "ConnectionOpFailed",
    "ConnectionService",
    "ConnectionServiceError",
    "Credential",
    "InMemorySecretStore",
    "InvalidConnection",
    "NeedsReauth",
    "NotPermitted",
    "OAuthApp",
    "OAuthAppMissing",
    "OAuthClient",
    "OAuthError",
    "OAuthUnauthorized",
    "OAuthUnavailable",
    "OpenBaoKV",
    "RefreshUnavailable",
    "SecretOAuthApps",
    "SecretStore",
    "SecretStoreError",
    "SecretStoreUnavailable",
    "connection_dict",
    "run_op",
]

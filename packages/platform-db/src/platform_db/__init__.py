"""The platform database: versioned SQL migrations and a schema snapshot (ADR 0007, #74)."""

from .database import ROLES, Database, TenantRequired, TenantUnavailable, tenant_uuid
from .runner import (
    MIGRATIONS,
    Applied,
    Migration,
    MigrationError,
    applied,
    connect,
    discover,
    migrate,
    status,
)

__all__ = [
    "MIGRATIONS",
    "ROLES",
    "Applied",
    "Database",
    "Migration",
    "MigrationError",
    "TenantRequired",
    "TenantUnavailable",
    "applied",
    "connect",
    "discover",
    "migrate",
    "status",
    "tenant_uuid",
]

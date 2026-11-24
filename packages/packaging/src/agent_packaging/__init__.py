"""Agent packages: one signed, reproducible OCI image per agent version (ADR 0010)."""

from .cosign import Cosign, OpenBaoKey, SignatureError, load_public_key
from .packager import (
    Opened,
    Package,
    PackagingError,
    build,
    open_package,
    push,
    verified_package,
)
from .registry import ImageRef, Registry, RegistryError

__all__ = [
    "Cosign",
    "ImageRef",
    "OpenBaoKey",
    "Opened",
    "Package",
    "PackagingError",
    "Registry",
    "RegistryError",
    "SignatureError",
    "build",
    "load_public_key",
    "open_package",
    "push",
    "verified_package",
]

"""Temporal worker for Agent Builder: specs run as durable workflows (phase 2, #54)."""

from .activities import AgentActivities
from .client import DEFAULT_TASK_QUEUE, TemporalEngine
from .payloads import (
    InMemoryObjectStore,
    OffloadingCodec,
    PayloadIntegrityError,
    S3ObjectStore,
    data_converter,
)
from .worker import build_worker
from .workflow import AgentRunWorkflow, TemporalRuntime

__all__ = [
    "DEFAULT_TASK_QUEUE",
    "AgentActivities",
    "AgentRunWorkflow",
    "EncryptionCodec",
    "InMemoryKeyService",
    "InMemoryObjectStore",
    "OffloadingCodec",
    "OpenBaoTransit",
    "PayloadDecryptionError",
    "PayloadIntegrityError",
    "S3ObjectStore",
    "TemporalEngine",
    "TemporalRuntime",
    "build_worker",
    "data_converter",
]

# Loaded on first use. Temporal re-imports this package inside its workflow
# sandbox, and the native `cryptography` extension can't be loaded twice there.
_LAZY = {
    "EncryptionCodec": "encryption",
    "InMemoryKeyService": "encryption",
    "OpenBaoTransit": "encryption",
    "PayloadDecryptionError": "encryption",
}


def __getattr__(name: str):  # PEP 562
    if name in _LAZY:
        from importlib import import_module

        return getattr(import_module(f".{_LAZY[name]}", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

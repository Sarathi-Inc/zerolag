"""Agent spec schema and validation for Agent Builder."""

from .common import SCHEMA_VERSION, CanonicalError
from .loader import SpecLoadError, load_spec, parse_spec
from .nodes import NODE_TYPES
from .refs import InvalidReferenceError, Reference, parse_reference
from .spec import AgentSpec

__version__ = "0.0.1"

__all__ = [
    "NODE_TYPES",
    "SCHEMA_VERSION",
    "AgentSpec",
    "CanonicalError",
    "InvalidReferenceError",
    "Reference",
    "SpecLoadError",
    "__version__",
    "load_spec",
    "parse_reference",
    "parse_spec",
]

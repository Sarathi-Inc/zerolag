"""The model proxy: the only route to model providers (ADR 0011)."""

from .catalog import CatalogError, Model, ModelCatalog, Provider
from .service import run_call

__all__ = ["CatalogError", "Model", "ModelCatalog", "Provider", "run_call"]

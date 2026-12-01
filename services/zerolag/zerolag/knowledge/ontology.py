"""An account's active ontology: which saved version it extracts with."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.knowledge.models import AccountOntology
from zerolag_ontology.load import base as base_ontology
from zerolag_ontology.model import Ontology, OntologyError
from zerolag_ontology.versions import OntologyStore


async def active_version(db: AsyncSession, account_id: str) -> str | None:
    return await db.scalar(
        select(AccountOntology.active_version).where(AccountOntology.account_id == account_id)
    )


async def load_version(store: OntologyStore, account_id: str, version: str) -> Ontology:
    """A saved version, or the shared base (which is never stored per account)."""
    base = base_ontology()
    if version == base.version:
        return base
    return await store.get(account_id, version)


async def active_ontology(db: AsyncSession, store: OntologyStore, account_id: str) -> Ontology:
    """The account's active ontology, or the base when none is active (or it can't be read)."""
    version = await active_version(db, account_id)
    if version is None:
        return base_ontology()
    try:
        return await load_version(store, account_id, version)
    except OntologyError:
        return base_ontology()

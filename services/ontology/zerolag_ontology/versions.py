"""Immutable, content-addressed ontology versions per account."""

from datetime import datetime

import yaml
from sqlalchemy import DateTime, MetaData, String, Text, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from zerolag_ontology.model import Ontology, OntologyError, from_content

SCHEMA = "knowledge"


class OntologyBase(DeclarativeBase):
    metadata = MetaData(schema=SCHEMA)


class OntologyVersion(OntologyBase):
    __tablename__ = "ontology_versions"

    account_id: Mapped[str] = mapped_column(String, primary_key=True)
    version: Mapped[str] = mapped_column(String, primary_key=True)
    parent: Mapped[str | None] = mapped_column(String, nullable=True)
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


async def create_ontology_tables(engine: AsyncEngine) -> None:
    """Create the ontology tables in the `knowledge` schema. Idempotent."""
    from sqlalchemy import text

    async with engine.begin() as conn:
        await conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
        await conn.run_sync(OntologyBase.metadata.create_all)


class OntologyStore:
    def __init__(self, engine: AsyncEngine):
        self._sm = async_sessionmaker(engine, expire_on_commit=False)

    async def save(self, account_id: str, ontology: Ontology) -> str:
        """Save a version and return its id. Saving identical content again changes nothing."""
        versioned = ontology if ontology.version else ontology.with_version(ontology.parent)
        expected = versioned.with_version(versioned.parent).version
        if versioned.version != expected:
            raise OntologyError("The ontology version doesn't match its content.")
        stmt = (
            insert(OntologyVersion)
            .values(
                account_id=account_id,
                version=versioned.version,
                parent=versioned.parent,
                content=versioned.to_yaml(),
            )
            .on_conflict_do_nothing(index_elements=["account_id", "version"])
        )
        async with self._sm() as session:
            await session.execute(stmt)
            await session.commit()
        return versioned.version

    async def get(self, version: str, *, account_id: str | None = None) -> Ontology:
        query = select(OntologyVersion).where(OntologyVersion.version == version)
        if account_id is not None:
            query = query.where(OntologyVersion.account_id == account_id)
        async with self._sm() as session:
            row = (await session.execute(query.limit(1))).scalar_one_or_none()
        if row is None:
            raise OntologyError("That ontology version doesn't exist.")
        ont = from_content(yaml.safe_load(row.content), parent=row.parent)
        return ont

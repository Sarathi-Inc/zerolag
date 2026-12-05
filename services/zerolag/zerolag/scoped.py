from typing import Annotated, Any, TypeVar

from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.accounts.deps import Db, current_user
from zerolag.accounts.models import User

T = TypeVar("T")


def _visible(model: type) -> tuple[Any, ...]:
    """A model's own filter for rows owners never reach through here (`owner_visible`)."""
    visible = getattr(model, "owner_visible", None)
    return (visible(),) if visible is not None else ()


class OwnerScope:
    """The only way user-facing code reads or writes owner-owned rows."""

    def __init__(self, db: AsyncSession, owner_id: str) -> None:
        self.db = db
        self.owner_id = owner_id

    async def get(self, model: type[T], id: str) -> T:
        row = await self.db.scalar(
            select(model).where(
                model.id == id,  # type: ignore[attr-defined]
                model.owner_id == self.owner_id,  # type: ignore[attr-defined]
                *_visible(model),
            )
        )
        if row is None:
            raise HTTPException(status_code=404, detail="Not found")
        return row

    async def list(
        self, model: type[T], *where: Any, order_by: Any = None, limit: int | None = None
    ) -> list[T]:
        stmt = select(model).where(
            model.owner_id == self.owner_id,  # type: ignore[attr-defined]
            *_visible(model),
            *where,
        )
        if order_by is not None:
            stmt = stmt.order_by(order_by)
        if limit is not None:
            stmt = stmt.limit(limit)
        return list((await self.db.scalars(stmt)).all())

    def add(self, obj: T) -> T:
        obj.owner_id = self.owner_id  # type: ignore[attr-defined]
        self.db.add(obj)
        return obj


async def owner_scope(db: Db, user: Annotated[User, Depends(current_user)]) -> OwnerScope:
    return OwnerScope(db, user.id)

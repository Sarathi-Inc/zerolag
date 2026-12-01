import hashlib
from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Scope:
    document_ids: frozenset[str]
    version: str

    @classmethod
    def of(cls, ids: Iterable[str]) -> "Scope":
        unique = frozenset(ids)
        version = hashlib.sha1("\n".join(sorted(unique)).encode()).hexdigest()
        return cls(document_ids=unique, version=version)

"""The trusted execution envelope: who a run is for (technical guide §5, #76).

A run's tenant and principal are set by the platform code that admits it (the
caller of `start` today, the gateway's verified identity from phase 6). They
never come from the spec, the run input, connector data or model output: the
spec can't even reference them (ADR 0004), and the validator rejects identity
fields in mappings.

The context travels *beside* the agent's data: on the execution record, and on
every model, connector and emit call. Executors and the operation journal take
the tenant from there, so a run input with a `tenant_id` field has no effect.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any

PRINCIPAL_KINDS = ("user", "service")
_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_ACTION = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")


class ContextNotValid(ValueError):
    """The run context is missing a tenant or principal, or one is malformed."""


@dataclass(frozen=True)
class RunContext:
    tenant_id: str
    principal_id: str
    principal_kind: str = "user"
    # The connector actions the caller may use, as `<connector>.<action>` (acceptance
    # #24). A run can only call an action the spec declares and grants *and* the
    # caller holds. None means the caller isn't restricted beyond the spec; the
    # gateway sets it from the caller's grants (phase 6).
    connector_actions: tuple[str, ...] | None = None
    # Which connection each of the spec's connectors uses, by spec connector name
    # (ADR 0009 §5, acceptance #22). Chosen and checked at admission; nothing in the
    # spec or the run input can name a connection.
    connections: dict[str, str] | None = None
    # The API key the run was started with, if any: rechecked when the run's
    # authorisation expires (ADR 0012 §5, acceptance #26).
    credential: str | None = None
    # When the run's authorisation expires (epoch seconds). After it, the next connector
    # call waits for a recheck: the principal is still a member, its key still valid,
    # every bound connection still active. None: no expiry (development and tests).
    authorized_until: float | None = None
    # The files the run may use (ADR 0019 §4, #244): those its input names, checked at
    # admission. Files its own steps make are its too. None: no files.
    files: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        try:
            canonical = str(uuid.UUID(str(self.tenant_id)))
        except ValueError:
            raise ContextNotValid(f"tenant_id is not a UUID: {self.tenant_id!r}") from None
        object.__setattr__(self, "tenant_id", canonical)
        if not isinstance(self.principal_id, str) or not 0 < len(self.principal_id) <= 200:
            raise ContextNotValid("principal_id must be a non-empty string of at most 200 chars")
        if self.principal_kind not in PRINCIPAL_KINDS:
            raise ContextNotValid(f"principal_kind must be one of {PRINCIPAL_KINDS}")
        if self.connector_actions is not None:
            actions = tuple(sorted(set(self.connector_actions)))
            bad = [a for a in actions if not isinstance(a, str) or not _ACTION.match(a)]
            if bad:
                raise ContextNotValid(f"connector_actions must be '<connector>.<action>': {bad}")
            object.__setattr__(self, "connector_actions", actions)
        if self.connections is not None:
            bindings = {}
            for name, connection in dict(self.connections).items():
                if not isinstance(name, str) or not _NAME.match(name):
                    raise ContextNotValid(f"not a connector name: {name!r}")
                try:
                    bindings[name] = str(uuid.UUID(str(connection)))
                except ValueError:
                    raise ContextNotValid(f"connection for {name!r} is not an ID") from None
            object.__setattr__(self, "connections", dict(sorted(bindings.items())))
        if self.credential is not None and (
            not isinstance(self.credential, str) or not 0 < len(self.credential) <= 200
        ):
            raise ContextNotValid("credential must be a non-empty string of at most 200 chars")
        if self.authorized_until is not None:
            if isinstance(self.authorized_until, bool) or not isinstance(
                self.authorized_until, int | float
            ):
                raise ContextNotValid("authorized_until must be a time in epoch seconds")
            object.__setattr__(self, "authorized_until", float(self.authorized_until))

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "tenant_id": self.tenant_id,
            "principal_id": self.principal_id,
            "principal_kind": self.principal_kind,
        }
        if self.connector_actions is not None:
            data["connector_actions"] = list(self.connector_actions)
        if self.connections is not None:
            data["connections"] = dict(self.connections)
        if self.credential is not None:
            data["credential"] = self.credential
        if self.authorized_until is not None:
            data["authorized_until"] = self.authorized_until
        if self.files:
            data["files"] = list(self.files)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> RunContext | None:
        if data is None:
            return None
        actions, files = data.get("connector_actions"), data.get("files")
        return cls(**{**data, "connector_actions": None if actions is None else tuple(actions),
                      "files": None if files is None else tuple(files)})  # fmt: skip

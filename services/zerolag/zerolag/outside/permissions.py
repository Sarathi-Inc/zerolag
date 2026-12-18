"""What a personal token may do: a set of permissions (Coolify-style), kept in order."""

from typing import TYPE_CHECKING

from zerolag.outside.keys import OutsideRefused

if TYPE_CHECKING:
    from zerolag.outside.models import PersonalToken

PERMISSIONS: tuple[str, ...] = (
    "read",
    "read:sensitive",
    "build",
    "use",
    "approve",
    "delegate",
    "deploy",
    "admin",
)
# What the Studio offers today; the rest are accepted by `normalise` for later plans.
OFFERED: frozenset[str] = frozenset(
    {"read", "read:sensitive", "build", "use", "delegate", "deploy", "admin"}
)

# Each of these includes reading; `use` and `delegate` don't (a token for giving tasks can't
# read every plan).
IMPLY_READ: frozenset[str] = frozenset({"read:sensitive", "build", "deploy", "admin"})

BAD_PERMISSIONS = (
    "Choose the token's permissions: read, read:sensitive, build, use, approve, delegate, "
    "deploy or admin (approve only with use)."
)


def normalise(given: list[str]) -> list[str]:
    """The permissions, each once, in `PERMISSIONS` order, with `read` added when one that
    includes reading (`IMPLY_READ`) is chosen."""
    chosen = set(given)
    if not chosen or not chosen <= set(PERMISSIONS):
        raise OutsideRefused(422, BAD_PERMISSIONS)
    if "approve" in chosen and "use" not in chosen:
        raise OutsideRefused(422, BAD_PERMISSIONS)
    if chosen & IMPLY_READ:
        chosen.add("read")
    return [p for p in PERMISSIONS if p in chosen]


def has(token: "PersonalToken", permission: str) -> bool:
    return permission in (token.permissions or [])

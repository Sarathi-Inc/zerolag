"""Import a skill folder from a public GitHub link: one archive from codeload.github.com
through the safe public fetch (no API, no token, nothing executed)."""

import asyncio
import io
import re
import tarfile
from collections.abc import Callable
from urllib.parse import unquote, urlsplit

from zerolag.skills.format import SkillError
from zerolag.tools import public_fetch
from zerolag.tools.public_fetch import FetchFailed, NotPublic, Resolver

BAD_LINK = "Paste a link to a GitHub folder that holds a SKILL.md."
TOO_LARGE = "That repository is too large to import (over 20 MB)."
CANT_DOWNLOAD = "Zerolag couldn't download that repository. Check that the link is public."
UNREADABLE = "That repository's archive couldn't be read."
MAX_MEMBERS = 5000
TOO_MANY_FILES = "That repository has too many files to import."
MAX_ARCHIVE_BYTES = 20 * 1024 * 1024
MAX_UNPACKED_BYTES = 100 * 1024 * 1024  # everything the archive unpacks to, kept or not
MAX_KEPT_FILE_BYTES = 1_000_000
FETCH_TIMEOUT_S = 20.0
_PART = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


def parse_link(url: str) -> tuple[str, str, str, str]:
    """(owner, repo, ref, folder) from a github.com link; a repo root means ref HEAD."""
    parts = urlsplit(url.strip())
    if parts.scheme != "https" or (parts.hostname or "").lower() != "github.com" or parts.port:
        raise SkillError(BAD_LINK)
    segs = [unquote(s) for s in parts.path.split("/") if s]
    if len(segs) < 2 or not all(_PART.match(s) for s in segs[:2]):
        raise SkillError(BAD_LINK)
    owner, repo = segs[0], segs[1].removesuffix(".git")
    rest = segs[2:]
    if not rest:
        return owner, repo, "HEAD", ""
    if rest[0] not in ("tree", "blob") or len(rest) < 2 or not _PART.match(rest[1]):
        raise SkillError(BAD_LINK)
    folder = rest[2:]
    if any(s in ("..", ".") for s in folder):
        raise SkillError(BAD_LINK)
    if folder and folder[-1] == "SKILL.md":
        folder = folder[:-1]
    return owner, repo, rest[1], "/".join(folder)


def _unpack(archive: bytes, folder: str) -> dict[str, bytes]:
    prefix = folder + "/" if folder else ""
    files: dict[str, bytes] = {}
    seen = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            count = 0
            while (member := tar.next()) is not None:
                tar.members.clear()  # don't keep every header in memory
                count += 1
                if count > MAX_MEMBERS:
                    raise SkillError(TOO_MANY_FILES)
                seen += max(member.size, 0)
                if seen > MAX_UNPACKED_BYTES:
                    raise SkillError(TOO_LARGE)
                if not member.isreg():
                    continue
                _top, _, path = member.name.partition("/")  # drop "<repo>-<ref>/"
                if not path.startswith(prefix) or path == prefix:
                    continue
                if member.size > MAX_KEPT_FILE_BYTES:
                    raise SkillError("A skill can be at most 1 MB in total.")
                handle = tar.extractfile(member)
                if handle is not None:
                    files[path[len(prefix) :]] = handle.read()
    except (tarfile.TarError, OSError, EOFError):
        raise SkillError(UNREADABLE) from None
    return files


async def fetch_github_folder(
    url: str,
    *,
    resolver: Resolver | None = None,
    client_factory: Callable[[], object] | None = None,
) -> dict[str, bytes]:
    """The files of the linked folder, paths relative to it. Raises SkillError (a sentence)."""
    owner, repo, ref, folder = parse_link(url)
    try:
        got = await public_fetch.public_get(
            f"https://codeload.github.com/{owner}/{repo}/tar.gz/{ref}",
            resolver=resolver or public_fetch.system_resolver,
            client_factory=client_factory or public_fetch.default_client_factory,  # type: ignore[arg-type]
            max_bytes=MAX_ARCHIVE_BYTES,
            timeout_s=FETCH_TIMEOUT_S,
            accept=("*/*",),
            read_error_body=False,
            schemes=("https",),
        )
    except (NotPublic, FetchFailed):
        raise SkillError(CANT_DOWNLOAD) from None
    if got.truncated:
        raise SkillError(TOO_LARGE)
    if got.status != 200:
        raise SkillError(CANT_DOWNLOAD)
    return await asyncio.to_thread(_unpack, got.body, folder)

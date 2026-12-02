"""Docker build context for an agent package. The package's own Dockerfile builds it."""

import io
import posixpath
import tarfile
from pathlib import PurePosixPath

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.generate.models import BuildFile


def image_tag(slug: str, build_id: str) -> str:
    return f"zerolag-agent/{slug}:{build_id}"


def _safe(path: str) -> str:
    p = PurePosixPath(path)
    normal = posixpath.normpath(path) if path else ""
    if (
        not path
        or p.is_absolute()
        or ".." in p.parts
        or "\\" in path
        or normal in (".", "")
        or normal != path
    ):
        raise ValueError(f"package path outside the package: {path!r}")
    return path


def context(files: dict[str, str]) -> bytes:
    """An uncompressed tar of every package file, reproducible (fixed mtime and owner)."""
    if "Dockerfile" not in files:
        raise ValueError("the package has no Dockerfile")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for path in sorted(files):
            data = files[path].encode()
            info = tarfile.TarInfo(_safe(path))
            info.size = len(data)
            info.mode = 0o644
            info.mtime = 0
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


STANDALONE_PREFIX = ".standalone/"  # the download's variants of a few files, kept with a build


async def _stored(session: AsyncSession, build_id: str) -> dict[str, str]:
    rows = await session.execute(
        select(BuildFile.path, BuildFile.content).where(BuildFile.build_id == build_id)
    )
    return {path: content for path, content in rows.all()}


async def package_files(session: AsyncSession, build_id: str) -> dict[str, str]:
    """The stored package of a build, keyed by path (not the `.standalone/` variants)."""
    return {
        p: c
        for p, c in (await _stored(session, build_id)).items()
        if not p.startswith(STANDALONE_PREFIX)
    }


async def standalone_variants(session: AsyncSession, build_id: str) -> dict[str, str]:
    """The files of the build's download that differ from the hosted package, by their
    package path; empty for a build that stored none."""
    return {
        p[len(STANDALONE_PREFIX) :]: c
        for p, c in (await _stored(session, build_id)).items()
        if p.startswith(STANDALONE_PREFIX)
    }

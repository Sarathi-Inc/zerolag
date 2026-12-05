"""Zerolag's own composite app actions, and the file transfers they need.

A composite action is one approval item that runs several provider actions in order, for work
where one step needs the previous step's result (a new folder's id), which a batch of plain
items can't pass along. It belongs to an app (its connection is the one the gate checks), it is
classified like any action (`config/app_risk.yaml`), and it runs only where provider actions
run: `connections.tools.execute`, from `app_run` under a standing permission or from the
approved-item executor.

`ZEROLAG_DRIVE_FILE_ATTACHMENT` (app `googledrive`): download one Gmail attachment, find or
create each folder along `folder_path` in Drive, upload the file there. The card shows the
folder path, the file name and the email's subject.

Downloads come from the provider as a file reference (a URL), fetched here with a size cap and
a timeout. The URL never appears in a result or an error.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

import httpx

from zerolag.connections.models import Connection
from zerolag.connections.provider import ActionInfo, ConnectionProvider

log = logging.getLogger(__name__)

MB = 1024 * 1024
MAX_FILE_BYTES = 20 * MB  # an attachment Zerolag downloads at all
DRIVE_UPLOAD_MAX = 5 * MB  # GOOGLEDRIVE_UPLOAD_FILE's own limit (its description says 5 MB)
DOWNLOAD_TIMEOUT_S = 30.0
COMPOSITE_TIMEOUT_S = 120.0

DOWNLOAD_FAILED = "The attachment couldn't be downloaded. Try again."
TOO_BIG = "This file is over 20 MB, so it wasn't filed."
TOO_BIG_FOR_DRIVE = "This file is over 5 MB, the most Drive filing can upload, so it wasn't filed."
WRONG_TYPE = "Only PDF, Word (DOCX) and image files are filed, so this one was skipped."
BAD_FOLDER = "That folder path isn't valid."
BAD_NAME = "That file name isn't valid."
NO_UPLOADS = "This app can't take uploads here."
MISSING = "That attachment wasn't found."

GMAIL = "gmail"
DRIVE = "googledrive"
GET_ATTACHMENT = "GMAIL_GET_ATTACHMENT"
FIND_FILE = "GOOGLEDRIVE_FIND_FILE"
CREATE_FOLDER = "GOOGLEDRIVE_CREATE_FOLDER"
UPLOAD_FILE = "GOOGLEDRIVE_UPLOAD_FILE"
DRIVE_FILING = "ZEROLAG_DRIVE_FILE_ATTACHMENT"
FOLDER_MIME = "application/vnd.google-apps.folder"
MAX_FOLDER_DEPTH = 8
MAX_SEGMENT = 100
MAX_NAME = 200

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
FILEABLE = {
    ".pdf": "application/pdf",
    ".docx": DOCX,
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".heic": "image/heic",
    ".heif": "image/heif",
}
FILEABLE_MIMES = set(FILEABLE.values())


class FileError(Exception):
    """Carries a plain sentence that is safe to show."""


# --- the registry --------------------------------------------------------------------------

# (app, owner id, the app's connection, its provider, args) -> the result
Runner = Callable[[Any, str, Connection, ConnectionProvider, dict], Awaitable[dict]]


@dataclass(frozen=True)
class Composite:
    app: str
    info: ActionInfo
    run: Runner
    # Other (app, action) pairs the agent must be allowed for this action to run.
    requires: tuple[tuple[str, str], ...] = ()
    # Plain actions of its own app that, when an agent may run them, allow this one too.
    allowed_as: tuple[str, ...] = ()
    timeout_s: float = COMPOSITE_TIMEOUT_S


_COMPOSITES: dict[tuple[str, str], Composite] = {}


def register(composite: Composite) -> None:
    _COMPOSITES[(composite.app, composite.info.name)] = composite


def get(app: str, action: str) -> Composite | None:
    return _COMPOSITES.get((app, action))


# --- files ---------------------------------------------------------------------------------


def fileable(name: str, mimetype: str | None = None) -> bool:
    """PDF, DOCX or a common image, by the name's extension or the given type."""
    if PurePosixPath(name.lower()).suffix in FILEABLE:
        return True
    return (mimetype or "").split(";")[0].strip().lower() in FILEABLE_MIMES


def mimetype_for(name: str, given: str | None = None) -> str:
    given = (given or "").split(";")[0].strip().lower()
    if given and given != "application/octet-stream":
        return given
    return FILEABLE.get(PurePosixPath(name.lower()).suffix, "application/octet-stream")


def clean_name(name: Any) -> str:
    """A file name only: no folders, no control characters, no leading dots."""
    text = str(name or "").replace("\\", "/").split("/")[-1]
    text = "".join(c for c in text if c.isprintable()).strip().lstrip(".").strip()
    return text[:MAX_NAME]


def folder_segments(path: Any) -> list[str]:
    """ "Documents/Insurance/Car" -> its folders. Empty: the Drive's root."""
    if path is None:
        return []
    if not isinstance(path, str):
        raise FileError(BAD_FOLDER)
    parts = [p.strip() for p in path.replace("\\", "/").split("/")]
    parts = [p for p in parts if p]
    if len(parts) > MAX_FOLDER_DEPTH or any(
        len(p) > MAX_SEGMENT or p in (".", "..") or not p.isprintable() for p in parts
    ):
        raise FileError(BAD_FOLDER)
    return parts


def _http(app: Any) -> httpx.AsyncClient:
    client = getattr(app.state, "file_http", None)
    if client is None:
        client = app.state.file_http = httpx.AsyncClient(
            trust_env=False, follow_redirects=True, timeout=DOWNLOAD_TIMEOUT_S
        )
    return client


async def download(
    app: Any, url: Any, max_bytes: int = MAX_FILE_BYTES, too_big: str = TOO_BIG
) -> bytes:
    """The bytes behind a provider's file reference, at most `max_bytes` (else `too_big`)."""
    if not isinstance(url, str) or not url.startswith("https://"):
        raise FileError(DOWNLOAD_FAILED)
    buf = bytearray()
    try:
        async with asyncio.timeout(DOWNLOAD_TIMEOUT_S):
            async with _http(app).stream("GET", url) as r:
                if r.status_code != 200:
                    raise FileError(DOWNLOAD_FAILED)
                try:
                    declared = int(r.headers.get("content-length") or 0)
                except ValueError:
                    declared = 0
                if declared > max_bytes:
                    raise FileError(too_big)
                async for chunk in r.aiter_bytes():
                    buf += chunk
                    if len(buf) > max_bytes:
                        raise FileError(too_big)
    except (httpx.HTTPError, TimeoutError):
        raise FileError(DOWNLOAD_FAILED) from None
    return bytes(buf)


def attachment_ref(out: Any) -> tuple[str | None, str | None, str | None]:
    """(name, mimetype, url) from GMAIL_GET_ATTACHMENT's result: `{file: {name, mimetype,
    s3url}}` (see tests/fixtures/composio_actions.json)."""
    if not isinstance(out, dict):
        return None, None, None
    file = out.get("file") if isinstance(out.get("file"), dict) else out
    name = file.get("name") if isinstance(file.get("name"), str) else None
    mime = file.get("mimetype") if isinstance(file.get("mimetype"), str) else None
    url = file.get("s3url") or file.get("url")
    return name, mime, url if isinstance(url, str) else None


# --- Drive filing ----------------------------------------------------------------------------


async def _do(
    sm: Any, owner_id: str, conn: Connection, provider: ConnectionProvider, action: str, args: dict
) -> dict:
    from zerolag.connections.tools import execute

    ok, out = await execute(sm, owner_id, conn, provider, action, args)
    if not ok:
        raise FileError(out)
    return out if isinstance(out, dict) else {}


def _quoted(text: str) -> str:
    return text.replace("\\", "\\\\").replace("'", "\\'")


async def _folder_id(
    sm: Any, owner_id: str, conn: Connection, provider: ConnectionProvider, segments: list[str]
) -> str | None:
    """Find or create each folder along the path; the last one's id (None: the root)."""
    parent: str | None = None
    for name in segments:
        q = (
            f"mimeType='{FOLDER_MIME}' and name='{_quoted(name)}' and "
            f"'{_quoted(parent or 'root')}' in parents and trashed=false"
        )
        found = await _do(
            sm, owner_id, conn, provider, FIND_FILE, {"q": q, "fields": "files(id,name)"}
        )
        files = found.get("files") if isinstance(found.get("files"), list) else []
        hit = next((f for f in files if isinstance(f, dict) and isinstance(f.get("id"), str)), None)
        if hit is not None:
            parent = hit["id"]
            continue
        args: dict[str, Any] = {"folder_name": name}
        if parent:
            args["parent_id"] = parent
        made = await _do(sm, owner_id, conn, provider, CREATE_FOLDER, args)
        new_id = made.get("id")
        if not isinstance(new_id, str) or not new_id:
            raise FileError(BAD_FOLDER)
        parent = new_id
    return parent


async def drive_file_attachment(
    app: Any, owner_id: str, conn: Connection, provider: ConnectionProvider, args: dict
) -> dict:
    from zerolag.connections.service import connection_for, provider_for, refusal_for

    sm = app.state.sessionmaker
    name = clean_name(args.get("name"))
    if not name:
        raise FileError(BAD_NAME)
    segments = folder_segments(args.get("folder_path"))
    message_id, attachment_id = args.get("message_id"), args.get("attachment_id")
    if not isinstance(message_id, str) or not isinstance(attachment_id, str):
        raise FileError(MISSING)
    # 1. the attachment, from the owner's own Gmail
    async with sm() as db:
        mail = await connection_for(db, owner_id, GMAIL)
    if sentence := refusal_for(mail):
        raise FileError(sentence)
    assert mail is not None
    mail_provider = provider_for(app, mail)
    if mail_provider is None:
        raise FileError(NO_UPLOADS)
    got = await _do(
        sm,
        owner_id,
        mail,
        mail_provider,
        GET_ATTACHMENT,
        {"message_id": message_id, "attachment_id": attachment_id, "file_name": name},
    )
    _, given_mime, url = attachment_ref(got)
    if not fileable(name, given_mime):
        raise FileError(WRONG_TYPE)
    content = await download(app, url, MAX_FILE_BYTES)
    if len(content) > DRIVE_UPLOAD_MAX:
        raise FileError(TOO_BIG_FOR_DRIVE)
    mime = mimetype_for(name, given_mime)
    # 2. the folders, then 3. the upload
    folder = await _folder_id(sm, owner_id, conn, provider, segments)
    upload = getattr(provider, "upload_file", None)
    if upload is None:
        raise FileError(NO_UPLOADS)
    s3key = await upload(owner_id, DRIVE, UPLOAD_FILE, name, mime, content)
    up_args: dict[str, Any] = {"file_to_upload": {"name": name, "mimetype": mime, "s3key": s3key}}
    if folder:
        up_args["folder_to_upload_to"] = folder
    done = await _do(sm, owner_id, conn, provider, UPLOAD_FILE, up_args)
    return {
        "filed": True,
        "name": name,
        "folder_path": "/".join(segments) or "My Drive",
        "file_id": done.get("id") if isinstance(done.get("id"), str) else None,
    }


register(
    Composite(
        app=DRIVE,
        info=ActionInfo(
            DRIVE_FILING,
            "Save an email attachment to a Google Drive folder",
            {
                "type": "object",
                "properties": {
                    "folder_path": {"type": "string", "maxLength": 1000},
                    "name": {"type": "string", "minLength": 1, "maxLength": MAX_NAME},
                    "subject": {"type": "string", "maxLength": 500},
                    "message_id": {"type": "string", "minLength": 1, "maxLength": 200},
                    "attachment_id": {"type": "string", "minLength": 1, "maxLength": 2000},
                },
                "required": ["name", "message_id", "attachment_id"],
                "additionalProperties": False,
            },
            risk_hint="write",
        ),
        run=drive_file_attachment,
        requires=((GMAIL, GET_ATTACHMENT),),
        allowed_as=(UPLOAD_FILE,),
    )
)

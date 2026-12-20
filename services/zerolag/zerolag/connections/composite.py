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

`ZEROLAG_SUPABASE_SAVE_ATTACHMENT` (app `supabase`): download one Gmail attachment and save it
as an object in a private Storage bucket. It never replaces an object (one already there counts
as saved), refuses a public bucket, and leaves out small images (signature logos).

Downloads come from the provider as a file reference (a URL), fetched here through the public
fetch checks (`tools/public_fetch.public_get`, https only): every hop's address must be public,
redirects are re-checked, with a size cap and a timeout. The URL never appears in a result or
an error.

What gets filed is decided by the file itself, not by the name the agent chose: the bytes must
be a PDF, a Word document or a common image (`sniff`), and the destination name's extension
must say the same type.
"""

import io
import logging
import re
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from zerolag.connections.models import Connection
from zerolag.connections.provider import ActionInfo, ConnectionProvider
from zerolag.tools.public_fetch import (
    FetchFailed,
    NotPublic,
    default_client_factory,
    public_get,
    system_resolver,
)

log = logging.getLogger(__name__)

MB = 1024 * 1024
MAX_FILE_BYTES = 50 * MB  # an attachment Zerolag downloads at all
DRIVE_UPLOAD_MAX = 5 * MB  # GOOGLEDRIVE_UPLOAD_FILE's own limit (its description says 5 MB)
DOWNLOAD_TIMEOUT_S = 30.0
COMPOSITE_TIMEOUT_S = 120.0
STORAGE_UPLOAD_S = 120.0
STORAGE_TIMEOUT_S = 240.0
SMALL_IMAGE_BYTES = 50 * 1024

DOWNLOAD_FAILED = "The attachment couldn't be downloaded. Try again."
TOO_BIG = "This file is over 50 MB, so it wasn't filed."
TOO_BIG_FOR_DRIVE = "This file is over 5 MB, the most Drive filing can upload, so it wasn't filed."
WRONG_TYPE = "Only PDF, Word (DOCX) and image files are filed, so this one was skipped."
MISMATCH = "The file name doesn't match what the attachment really is, so it wasn't filed."
UNCHECKED = "This attachment couldn't be checked, so it wasn't filed."
NOT_PUBLIC_FILE = "The attachment's download address isn't public, so Zerolag won't open it."
BAD_FOLDER = "That folder path isn't valid."
BAD_NAME = "That file name isn't valid."
NO_UPLOADS = "This app can't take uploads here."
MISSING = "That attachment wasn't found."
NOT_STORED = "Only PDF, Word, Excel and image files are saved, so this one was skipped."
SMALL_IMAGE = "This is a small image, likely a logo, so it was skipped."
PUBLIC_BUCKET = "That bucket is public, so Zerolag won't save email attachments there."
BAD_BUCKET = "That project or bucket isn't valid."

GMAIL = "gmail"
DRIVE = "googledrive"
GET_ATTACHMENT = "GMAIL_GET_ATTACHMENT"
FIND_FILE = "GOOGLEDRIVE_FIND_FILE"
CREATE_FOLDER = "GOOGLEDRIVE_CREATE_FOLDER"
UPLOAD_FILE = "GOOGLEDRIVE_UPLOAD_FILE"
DRIVE_FILING = "ZEROLAG_DRIVE_FILE_ATTACHMENT"
SUPABASE = "supabase"
GET_BUCKET = "SUPABASE_GET_STORAGE_BUCKET"
OBJECT_INFO = "SUPABASE_GET_STORAGE_OBJECT_INFO"
UPLOAD_OBJECT = "SUPABASE_UPLOAD_STORAGE_OBJECT"
SUPABASE_SAVING = "ZEROLAG_SUPABASE_SAVE_ATTACHMENT"
PROJECT_REF = re.compile(r"[a-z]{20}")
BUCKET = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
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
    ".heif": "image/heic",
}
EXTENSION = {  # each type's usual extension
    "application/pdf": ".pdf",
    DOCX: ".docx",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/heic": ".heic",
}
TYPE_NAMES = {
    "application/pdf": "PDF",
    DOCX: "Word document",
    "image/jpeg": "JPEG image",
    "image/png": "PNG image",
    "image/gif": "GIF image",
    "image/webp": "WebP image",
    "image/heic": "HEIC image",
}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
XLS = "application/vnd.ms-excel"
DOC = "application/msword"
STORABLE = {
    **FILEABLE,
    ".xlsx": XLSX,
    ".xls": XLS,
    ".doc": DOC,
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
}
TYPE_NAMES |= {
    XLSX: "Excel sheet",
    XLS: "Excel sheet",
    DOC: "Word document",
    "image/tiff": "TIFF image",
}
_MIME_ALIASES = {"image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg", "image/heif": "image/heic"}
GENERIC_MIMES = ("", "application/octet-stream", "binary/octet-stream")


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


def _mime(value: str | None) -> str:
    plain = (value or "").split(";")[0].strip().lower()
    return _MIME_ALIASES.get(plain, plain)


def type_of_name(name: str, types: dict[str, str] = FILEABLE) -> str | None:
    """The type a name's extension says, out of `types`, or None."""
    return types.get(PurePosixPath(name.lower()).suffix)


def _has_extension(name: str) -> bool:
    suffix = PurePosixPath(name.lower()).suffix
    return 1 < len(suffix) <= 6 and suffix[1:].isalnum()


def real_type(name: str, mimetype: str | None, types: dict[str, str] = FILEABLE) -> str | None:
    """The fileable type of an attachment from its own (original) name and type: the two must
    agree when both say something; a generic type defers to the name. None: not fileable."""
    by_name, given = type_of_name(name, types), _mime(mimetype)
    if by_name is None and _has_extension(name):
        return None  # a name that says another type (an .exe)
    if given in GENERIC_MIMES:
        return by_name
    if given not in types.values():
        return None
    return given if by_name in (None, given) else None


def sniff(content: bytes) -> str | None:
    """The fileable type the bytes really are, from their signature, or None."""
    head = content[:16]
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1", b"msf1", b"heif"):
        return "image/heic"
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as z:
                if "word/document.xml" in z.namelist():
                    return DOCX
        except (zipfile.BadZipFile, ValueError):
            return None
    return None


def storable_type(content: bytes, name: str) -> str | None:
    """The type of a file to store, from its bytes; old Word and Excel files share one signature, so the name picks."""
    if (mime := sniff(content)) is not None:
        return mime
    if content.startswith((b"II*\x00", b"MM\x00*")):
        return "image/tiff"
    if content.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        said = type_of_name(name, STORABLE)
        return said if said in (DOC, XLS) else None
    if content.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as z:
                return XLSX if "xl/workbook.xml" in z.namelist() else None
        except (zipfile.BadZipFile, ValueError):
            return None
    return None


def object_part(text: str) -> str:
    """One part of an object's path, with the characters Storage refuses replaced by `_`."""
    return re.sub(r"[^A-Za-z0-9!\-.*'()&$@=;:+,? _]", "_", text)


def type_name(mime: str) -> str:
    return TYPE_NAMES.get(mime, "file")


def destination_name(name: str, mime: str) -> str | None:
    """The name to save a file of type `mime` as: `name`, with the type's extension added
    when it has none. None: the name's extension says another type."""
    suffix = PurePosixPath(name.lower()).suffix
    said = FILEABLE.get(suffix)
    if said == mime:
        return name
    if said is None and not _has_extension(name):
        return f"{name}{EXTENSION[mime]}"[:MAX_NAME]
    return None


def clean_name(name: Any) -> str:
    """A file name only: no folders, no control characters, no leading dots."""
    text = str(name or "").replace("\\", "/").split("/")[-1]
    text = "".join(c for c in text if c.isprintable()).strip().lstrip(".").strip()
    return text[:MAX_NAME]


def folder_segments(path: Any) -> list[str]:
    """ "Documents/Projects/2026" -> its folders. Empty: the Drive's root."""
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


async def download(
    app: Any, url: Any, max_bytes: int = MAX_FILE_BYTES, too_big: str = TOO_BIG
) -> bytes:
    """The bytes behind a provider's file reference, at most `max_bytes` (else `too_big`).
    https only, public addresses only, each redirect re-checked (`public_get`). Tests set
    `app.state.file_http_factory` (a MockTransport client) and `app.state.tools_resolver`."""
    if not isinstance(url, str):
        raise FileError(DOWNLOAD_FAILED)
    try:
        got = await public_get(
            url,
            resolver=getattr(app.state, "tools_resolver", None) or system_resolver,
            client_factory=getattr(app.state, "file_http_factory", None) or default_client_factory,
            max_bytes=max_bytes,
            timeout_s=DOWNLOAD_TIMEOUT_S,
            max_redirects=3,
            accept=("*/*",),
            read_error_body=False,
            schemes=("https",),
        )
    except NotPublic:
        raise FileError(NOT_PUBLIC_FILE) from None
    except FetchFailed:
        raise FileError(DOWNLOAD_FAILED) from None
    if got.status != 200:
        raise FileError(DOWNLOAD_FAILED)
    if got.truncated:
        raise FileError(too_big)
    return got.body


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
    sm: Any,
    owner_id: str,
    conn: Connection,
    provider: ConnectionProvider,
    action: str,
    args: dict,
    timeout_s: float | None = None,
) -> dict:
    from zerolag.connections.tools import PROVIDER_TIMEOUT_S, execute, uncapped

    with uncapped():  # read here in code: whole, with its file links
        ok, out = await execute(
            sm, owner_id, conn, provider, action, args, timeout_s=timeout_s or PROVIDER_TIMEOUT_S
        )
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


async def _mail_attachment(
    app: Any, owner_id: str, args: dict, original: str, types: dict[str, str], wrong_type: str
) -> bytes:
    """One attachment's bytes, from the owner's own Gmail."""
    from zerolag.connections.service import connection_for, provider_for, refusal_for

    sm = app.state.sessionmaker
    message_id, attachment_id = args.get("message_id"), args.get("attachment_id")
    if not isinstance(message_id, str) or not isinstance(attachment_id, str):
        raise FileError(MISSING)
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
        {"message_id": message_id, "attachment_id": attachment_id, "file_name": original},
    )
    _, given_mime, url = attachment_ref(got)
    if _mime(given_mime) not in GENERIC_MIMES and _mime(given_mime) not in types.values():
        raise FileError(wrong_type)
    return await download(app, url, MAX_FILE_BYTES)


async def drive_file_attachment(
    app: Any, owner_id: str, conn: Connection, provider: ConnectionProvider, args: dict
) -> dict:
    sm = app.state.sessionmaker
    name = clean_name(args.get("name"))
    if not name:
        raise FileError(BAD_NAME)
    original = clean_name(args.get("original_name")) or name
    segments = folder_segments(args.get("folder_path"))
    # 1. the attachment, from the owner's own Gmail
    content = await _mail_attachment(app, owner_id, args, original, FILEABLE, WRONG_TYPE)
    if len(content) > DRIVE_UPLOAD_MAX:
        raise FileError(TOO_BIG_FOR_DRIVE)
    # What the bytes are decides, whatever the names say; the name must say the same.
    mime = sniff(content)
    if mime is None:
        raise FileError(WRONG_TYPE)
    if type_of_name(name) != mime:
        raise FileError(MISMATCH)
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
                    "original_name": {"type": "string", "maxLength": MAX_NAME},
                    "file_type": {"type": "string", "maxLength": 50},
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


# --- Supabase Storage ------------------------------------------------------------------------


async def _private_bucket(
    sm: Any, owner_id: str, conn: Connection, provider: ConnectionProvider, ref: str, bucket: str
) -> None:
    """Refuses unless the bucket says it is private."""
    args = {"project_ref": ref, "bucket_id": bucket}
    out = await _do(sm, owner_id, conn, provider, GET_BUCKET, args)
    found = out.get("data") if isinstance(out.get("data"), dict) else out
    if found.get("public") is not False:
        raise FileError(PUBLIC_BUCKET if found.get("public") is True else BAD_BUCKET)


async def _stored(
    sm: Any, owner_id: str, conn: Connection, provider: ConnectionProvider, where: dict
) -> bool:
    """Whether an object is already at that path."""
    try:
        await _do(sm, owner_id, conn, provider, OBJECT_INFO, where)
    except FileError:
        return False
    return True


async def supabase_save_attachment(
    app: Any, owner_id: str, conn: Connection, provider: ConnectionProvider, args: dict
) -> dict:
    """Save one Gmail attachment as a new object in a private Storage bucket."""
    sm = app.state.sessionmaker
    ref, bucket = args.get("project_ref"), args.get("bucket")
    if not isinstance(ref, str) or not PROJECT_REF.fullmatch(ref):
        raise FileError(BAD_BUCKET)
    if not isinstance(bucket, str) or not BUCKET.fullmatch(bucket):
        raise FileError(BAD_BUCKET)
    name = clean_name(args.get("name"))
    original = clean_name(args.get("original_name")) or name
    if not name:
        raise FileError(BAD_NAME)
    segments = folder_segments(args.get("folder_path"))
    path = "/".join(object_part(p) for p in (*segments, name))
    where = {"project_ref": ref, "bucket_name": bucket, "object_path": path}
    result = {"bucket": bucket, "path": path, "name": original}
    await _private_bucket(sm, owner_id, conn, provider, ref, bucket)
    if await _stored(sm, owner_id, conn, provider, where):
        return {"saved": True, "already_there": True, **result}
    content = await _mail_attachment(app, owner_id, args, original, STORABLE, NOT_STORED)
    mime = storable_type(content, name)
    if mime is None:
        raise FileError(NOT_STORED)
    if type_of_name(name, STORABLE) != mime:
        raise FileError(MISMATCH)
    if mime.startswith("image/") and len(content) < SMALL_IMAGE_BYTES:
        return {"saved": False, "note": SMALL_IMAGE, **result}
    upload = getattr(provider, "upload_file", None)
    if upload is None:
        raise FileError(NO_UPLOADS)
    s3key = await upload(owner_id, SUPABASE, UPLOAD_OBJECT, path.split("/")[-1], mime, content)
    up_args = {
        **where,
        "file": {"name": path.split("/")[-1], "mimetype": mime, "s3key": s3key},
        "content_type": mime,
        "x_upsert": False,
    }
    await _do(sm, owner_id, conn, provider, UPLOAD_OBJECT, up_args, timeout_s=STORAGE_UPLOAD_S)
    return {"saved": True, "already_there": False, "size_bytes": len(content), **result}


register(
    Composite(
        app=SUPABASE,
        info=ActionInfo(
            SUPABASE_SAVING,
            "Save an email attachment to a private Supabase Storage bucket",
            {
                "type": "object",
                "properties": {
                    "project_ref": {"type": "string", "pattern": "^[a-z]{20}$"},
                    "bucket": {"type": "string", "minLength": 1, "maxLength": 100},
                    "folder_path": {"type": "string", "maxLength": 1000},
                    "name": {"type": "string", "minLength": 1, "maxLength": MAX_NAME},
                    "subject": {"type": "string", "maxLength": 500},
                    "original_name": {"type": "string", "maxLength": MAX_NAME},
                    "file_type": {"type": "string", "maxLength": 50},
                    "message_id": {"type": "string", "minLength": 1, "maxLength": 200},
                    "attachment_id": {"type": "string", "minLength": 1, "maxLength": 2000},
                },
                "required": ["project_ref", "bucket", "name", "message_id", "attachment_id"],
                "additionalProperties": False,
            },
            risk_hint="write",
        ),
        run=supabase_save_attachment,
        requires=((GMAIL, GET_ATTACHMENT),),
        allowed_as=(UPLOAD_OBJECT,),
        timeout_s=STORAGE_TIMEOUT_S,
    )
)

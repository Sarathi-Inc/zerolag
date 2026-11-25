# 0019. Files in runs

- Status: proposed
- Date: 2026-11-25
- Issue: [#243](https://github.com/Sarathi-Inc/agent-builder/issues/243)

## Context

Runs move only JSON today. Phase 14's second track needs agents that take, read, make and send files: a PDF uploaded to a run (#244), text extracted from it (#245), a PDF rendered from the run's data (#246), and an email sent with that PDF attached (#247). This ADR says how a file enters a run, moves through it and leaves it.

What the platform already has:
- **Knowledge uploads** (ADR 0008, #219): the gateway stores the file, and a durable workflow on the ingestion workers scans it with **ClamAV** and parses it with **Tika**. Its media types are an allow-list, and its size is capped at 50 MB.
- **Object storage**, with every tenant's objects under `tenants/<tenant>/`. Tenant deletion empties that prefix. Run payloads are stored there **encrypted** (envelope encryption: a data key per payload, wrapped by OpenBao's transit key, #57). Knowledge originals and the files pieces write are not.
- **Pieces write files** through `context.files.write`. The piece runtime returns them as `agent-builder-file://<n>/<name>`, and the worker stores them under `tenants/<tenant>/connector-files/<run>/…`, then puts the **raw object key** in the step's output.
- **Pieces read files** as Activepieces `File` values (`{filename, extension, base64}`): Gmail's send takes `attachments[].file`. A sandbox can't reach object storage: it reaches only its egress proxy (ADR 0010).

### Facts checked on 2026-11-25

- **JSON Schema 2020-12** defines `contentMediaType` and `contentEncoding` as annotations, and `format` as an annotation unless a validator asserts it. Unknown keywords are ignored. So a contract can mark a file without breaking any validator.
- **WeasyPrint** (BSD-3-Clause) renders HTML and CSS to PDF in Python. It fetches every resource a document names through its `url_fetcher`, which an application may replace. That's where remote and `file:` URLs must be refused.
- **Tika** is already in every deployment (compose, and the chart's `tika`), and parses PDF, Office, OpenDocument, RTF, HTML and text.
- **ClamAV** is already in every deployment where uploads are on (the chart's `clamav`).

## Decision

### 1. A file is a platform object, referenced by ID

- **Each file has a row** in a new `files` table: tenant, ID, name, media type, size, SHA-256, **state** (`scanning`, `clean`, `refused`), where it came from (`upload`, `connector`, `render`), who or what owns it (a principal for an upload, a run for the others), when it expires, and when it was made. Its bytes are in object storage under `tenants/<tenant>/files/<id>`.
- **Every file is encrypted at rest** with the same envelope encryption as run payloads: a data key per file, wrapped by the transit key. Neither object storage nor a backup of it holds a file in the clear. (Knowledge originals and today's connector files aren't encrypted; §9.)
- **A run never carries a file's bytes**, only a **reference**: `{"file_id": "fil_…", "name": "…", "media_type": "…", "size": n}`. Workflow history, run payloads, traces, logs and webhooks see references only.

### 2. Contracts say where files go

- **A contract marks a file** with `format: file` on an object property, optionally narrowed by `contentMediaType` (a media type, or a list in `x-media-types`) and `x-max-bytes`:

  ```yaml
  contract:
    input:
      type: object
      required: [invoice]
      properties:
        invoice: { type: object, format: file, x-media-types: [application/pdf], x-max-bytes: 10485760 }
  ```

- **Publishing checks** that a file property is an object, and that its media types are ones the platform takes. Every file reference in a run's input and output must name a file of the right type and size.

### 3. Uploading, and scanning

- **`POST /v1/files`** takes the raw body, its `Content-Type` and a file name, as knowledge uploads do. The file is stored encrypted, in state `scanning`, and a workflow on the ingestion workers scans it with ClamAV. `clean` makes it usable; anything else makes it `refused`, deletes its bytes and records why. The answer is the file's reference and state; `GET /v1/files/{id}` follows it.
- **Media types** come from an allow-list: the knowledge list (PDF, text, Markdown, HTML, CSV, Word, OpenDocument, RTF), plus PNG, JPEG, GIF and WebP. Anything else is refused. The type is checked against the content's magic bytes, not just taken from `Content-Type`.
- **Size:** 25 MB by default. A tenant's plan sets it, and its total stored bytes.
- **Who may use an upload:** the person who uploaded it, in the runs they start. A file is never usable by another tenant (RLS, the object prefix, and the encryption context), and only an owner or admin sees another person's uploads.

### 4. A run may use only its own files

- **At admission,** every file in a run's input must be `clean`, readable by the caller, and of the type and size its contract allows. Those files become the run's **file scope**, recorded in its trusted context.
- **During the run,** a step may use a file only if it's in the run's scope: one from its input, or one a step of this run produced. A model that writes another file's ID into a step's input gets `not_authorized`, so a run can't be steered into reading or sending a file it was never given.

### 5. Into steps

- **Connector steps:** the worker resolves each reference in a step's input into the piece's own `File` value, `{filename, extension, base64}`, and sends the bytes in the call. A sandbox never reads object storage, and holds no storage credentials. At most 20 MB of files per call, a setting.
- **Text extraction** (#245) is a platform node. The worker sends the file to Tika, with limits on size, pages and characters, and the text it returns is marked untrusted, like a connector read.
- **Models** get text, never files, in this phase.

### 6. Out of steps

- **A file a piece writes** (an email's attachment, say) becomes a run file: stored encrypted, scanned before any step can use it (it came from outside), and returned in the step's output as a reference. Raw object keys never appear again.
- **Rendering** (#246) is a platform node, run by a separate **renderer** service:
  - it turns HTML into a PDF with WeasyPrint;
  - its template is part of the version (in the spec, so it's reviewed when the agent is published), filled with the run's data through autoescaped Jinja2;
  - it has **no network**: its `url_fetcher` refuses every URL except embedded `data:` resources, and its fonts are bundled. It runs as its own container, on a network that reaches nothing;
  - it's bounded: 30 seconds, 50 pages, 10 MB out;
  - the PDF becomes a run file, which needs no scan because it's made only from the run's own data.

### 7. Out of runs

- **A run's output** holds references.
- **Downloads** go through the gateway: `GET /v1/files/{id}/content`, for anyone who may read the run, or for an upload's owner. It's streamed with `Content-Disposition: attachment` and `X-Content-Type-Options: nosniff`, and never shown inline, so an uploaded HTML file can't run as the platform's page. Each download is an audit event.
- **No pre-signed storage URLs:** they would skip the gateway's checks, its audit and decryption.
- **A2A** gives a file as a `FilePart` whose URI is that download. **MCP** gives a resource link to it. Neither carries bytes inline.

### 8. Retention and deletion

- **An upload no run uses** expires after 7 days.
- **A run's files** last as long as its run, by the tenant's run retention.
- **Deletion:** tenant deletion removes its rows and its `tenants/<tenant>/` prefix. Forgetting a person deletes their uploads. `DELETE /v1/files/{id}` lets an uploader delete their own file.
- **Bytes are deleted with their row.** A file whose scan refused it never keeps its bytes.

### 9. Also

- **Knowledge originals and today's connector files** move to the same encrypted storage, as part of #244.
- **Metering:** stored bytes count against the tenant's plan. Extraction and rendering are metered as platform calls.

## Consequences

- Files are as protected as the rest of a run: encrypted at rest, scoped to their tenant, scanned when they come from outside, and usable only by the run they belong to.
- New pieces:
  - a `files` table and API;
  - file handling in admission, in connector steps and in step outputs;
  - an extraction node and a render node;
  - a renderer service with no network.
- Pieces receive file bytes in their call, so per-call file size is bounded by what a sandbox call can carry (20 MB by default).
- A file a piece writes isn't usable until its scan is done. That can add seconds to a step that hands an attachment on.

## Rejected alternatives

- **Files as base64 in a run's input and output.** That bloats workflow history (Temporal warns past 256 KB), puts every file in every payload, and gives no scanning and no scope.
- **Sandboxes reading storage themselves.** That puts storage credentials, and a route to storage, inside every sandbox.
- **Rendering in the sandbox.** That adds WeasyPrint and its fonts to every package, and the piece runtime is Node. A separate renderer is smaller, and easier to cut off from the network.
- **Rendering with headless Chrome.** A much bigger attack surface, a heavier image, and the same need to block every fetch.
- **Pre-signed storage URLs for downloads.** They bypass the gateway's permission check, audit and decryption.

## Review questions

1. **Size:** 25 MB per upload and 20 MB of files per connector call. Right defaults?
2. **Media types:** the knowledge list plus PNG, JPEG, GIF and WebP. Anything to add, such as ZIP or spreadsheets?
3. **Retention:** unused uploads after 7 days; run files with their run. Right?
4. **Models never see files** in this phase, only extracted text. Agreed?
5. **Moving knowledge originals and connector files to encrypted storage** as part of #244. Agreed?

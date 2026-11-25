"""The built-in `platform` connector's actions: memory and knowledge (ADR 0008 §1, #81).

Agents call these through ordinary connector nodes. They run in the worker,
against the platform database, inside the run's tenant (ADR 0007):

* **Identity** (tenant, principal) comes from the run's trusted context, and
  the **policy** (agent ID, memory categories and retention, knowledge sources
  and `top_k`) from the spec. Both ride beside the call's data (`ConnectorCall`),
  which can only narrow them: a node can ask for fewer categories or results,
  never more.
* **`knowledge.search`** is permission-filtered twice (#80, acceptance #28),
  and limited to the spec's knowledge sources. Its results are data, with
  citations; they reach a model only through an input mapping.
* **`memory.write`** is exactly-once: the memory carries the call's operation ID.
* **`files.extract_text`** (ADR 0019 §5, #245) reads one of the run's own clean files
  with Tika, bounded in size, pages and characters. Its text is untrusted data, marked
  so: a model gets it as data, like any connector read, never as instructions.
"""

from __future__ import annotations

from typing import Any

from agent_engine import ConnectorCall, NodeError, StepResult
from agent_engine.operations import operation_id, request_hash
from agent_spec import CanonicalError
from platform_db.memory import CategoryNotAllowed, MemoryStore

from .knowledge.search import KnowledgeSearch

DEFAULT_PAGES, MAX_PAGES = 100, 500
DEFAULT_CHARACTERS, MAX_CHARACTERS = 100_000, 500_000


def _deny(message: str) -> NodeError:
    return NodeError(CanonicalError.NOT_AUTHORIZED, message)


def _invalid(message: str) -> NodeError:
    return NodeError(CanonicalError.INVALID_INPUT, message)


class PlatformActions:
    def __init__(
        self,
        *,
        memory: MemoryStore | None = None,
        search: KnowledgeSearch | None = None,
        embeddings: Any = None,  # knowledge.embeddings.Embeddings: memories by meaning (#220)
        files: Any = None,  # run_files.RunFiles: the run's files (#245)
        parser: Any = None,  # knowledge.parser.Parser (Tika): their text
        renderer: Any = None,  # renderer_client.RendererClient: PDFs (#246)
        max_extract_bytes: int = 25 * 1024 * 1024,
    ) -> None:
        self.memory, self.search, self.embeddings = memory, search, embeddings
        self.files, self.parser, self.max_extract_bytes = files, parser, max_extract_bytes
        self.renderer = renderer

    async def run(self, call: ConnectorCall) -> StepResult:
        policy = call.platform
        if policy is None:
            raise _invalid("not a platform action")
        if not call.tenant_id or not call.principal_id:
            raise _deny("platform actions need the run's tenant and principal")
        handler = {
            "knowledge.search": self._knowledge_search,
            "memory.read": self._memory_read,
            "memory.write": self._memory_write,
            "files.extract_text": self._extract_text,
            "files.render_pdf": self._render_pdf,
        }.get(call.action)
        if handler is None:
            raise _invalid(f"unknown platform action '{call.action}'")
        return await handler(call, policy)

    # --- files ---------------------------------------------------------------------------

    async def _extract_text(self, call: ConnectorCall, policy: Any) -> StepResult:
        from agent_spec.catalog import EXTRACTABLE_TYPES

        from .knowledge.parser import DocumentNotParseable, ParserUnavailable

        if self.files is None or self.parser is None:
            raise NodeError(CanonicalError.CONNECTOR_ERROR, "text extraction isn't available")
        max_pages = int(call.input.get("max_pages") or DEFAULT_PAGES)
        max_chars = int(call.input.get("max_characters") or DEFAULT_CHARACTERS)
        if not (0 < max_pages <= MAX_PAGES and 0 < max_chars <= MAX_CHARACTERS):
            raise _invalid(f"at most {MAX_PAGES} pages and {MAX_CHARACTERS} characters")
        row, data = await self.files.load(call, call.input.get("file"),
                                          max_bytes=self.max_extract_bytes)  # fmt: skip
        if row.media_type not in EXTRACTABLE_TYPES:
            raise _invalid(f"{row.name} is {row.media_type}: text can't be extracted from it")
        try:
            doc = await self.parser.parse(data, media_type=row.media_type, filename=row.name)
        except DocumentNotParseable as exc:
            raise _invalid(f"{row.name}: {exc}") from None
        except ParserUnavailable as exc:  # retried
            raise NodeError(CanonicalError.CONNECTOR_ERROR, str(exc)) from None
        pages = max((b.page for b in doc.blocks if b.page), default=None)
        parts, size, truncated = [], 0, False
        for block in doc.blocks:
            if block.page and block.page > max_pages:
                truncated = True
                break
            text = ("#" * block.heading_level + " " if block.heading_level else "") + block.text
            if size + len(text) > max_chars:
                parts.append(text[: max(0, max_chars - size)])
                truncated = True
                break
            parts.append(text)
            size += len(text) + 2
        text = "\n\n".join(parts)[:max_chars]
        return StepResult(
            {
                "text": text,
                "pages": pages,
                "pages_read": None if pages is None else min(pages, max_pages),
                "characters": len(text),
                "truncated": truncated,
                "media_type": row.media_type,
                "file": row.ref(),
                "untrusted": True,  # data from a document: never instructions
            }
        )

    async def _render_pdf(self, call: ConnectorCall, policy: Any) -> StepResult:
        """A PDF from the spec's template and the run's data (ADR 0019 §6, #246), by the
        renderer, which reaches no network. It becomes one of the run's files."""
        from .renderer_client import RendererError

        if self.files is None or self.renderer is None:
            raise NodeError(CanonicalError.CONNECTOR_ERROR, "PDF rendering isn't available")
        template, data = call.input.get("template"), call.input.get("data") or {}
        filename = call.input.get("filename")
        if not isinstance(template, str) or not isinstance(data, dict):
            raise _invalid("files.render_pdf needs a template and data")
        if not isinstance(filename, str) or not filename.lower().endswith(".pdf"):
            raise _invalid("files.render_pdf needs a filename ending .pdf")
        name = "".join(ch for ch in filename if ch >= " " and ch not in '/\\"')[:200] or "file.pdf"
        max_pages = min(int(call.input.get("max_pages") or 50), 50)
        try:
            done = await self.renderer.render(template, data, max_pages=max_pages)
        except RendererError as exc:
            code = CanonicalError.CONNECTOR_ERROR if exc.retryable else (
                CanonicalError.LIMIT_REACHED if exc.code == "limit_reached"
                else CanonicalError.INVALID_INPUT)  # fmt: skip
            raise NodeError(code, f"the PDF didn't render: {exc.message}") from None
        if not done.pdf.startswith(b"%PDF-"):
            raise NodeError(CanonicalError.CONNECTOR_ERROR, "the renderer didn't answer a PDF")
        row = await self.files.add_rendered(call, name, done.pdf)
        return StepResult({"file": row.ref(), "pages": done.pages, "size": row.size})

    # --- knowledge -----------------------------------------------------------------------

    async def _knowledge_search(self, call: ConnectorCall, policy: Any) -> StepResult:
        knowledge = policy.get("knowledge")
        if not knowledge or knowledge.get("access") != "read":
            raise _deny("this agent has no knowledge access")
        if self.search is None:
            raise NodeError(CanonicalError.CONNECTOR_ERROR, "knowledge search isn't available")
        query = call.input.get("query")
        if not isinstance(query, str) or not query.strip():
            raise _invalid("knowledge.search needs a query")
        top_k = min(int(call.input.get("top_k") or knowledge["top_k"]), knowledge["top_k"])
        result = await self.search.search(
            call.tenant_id,  # type: ignore[arg-type] - checked in run()
            principal_id=call.principal_id,  # type: ignore[arg-type]
            query=query,
            source_ids=knowledge["sources"],  # only the spec's sources, never others
            top_k=top_k,
        )
        return StepResult(
            {
                "results": [
                    {
                        "text": h.text,
                        "headings": list(h.heading_path),
                        "source_name": h.source_name,
                        "score": round(h.score, 6),
                        "citation": h.citation,
                    }
                    for h in result.hits
                ],
                "citations": result.citations,
                "keyword_only": result.keyword_only,
            }
        )

    # --- memory ------------------------------------------------------------------------------

    def _memory_policy(self, policy: Any, *, write: bool) -> dict[str, Any]:
        memory = policy.get("memory")
        allowed = ("read_write",) if write else ("read", "read_write")
        if not memory or memory.get("access") not in allowed:
            raise _deny(f"this agent may not {'write' if write else 'read'} memory")
        if self.memory is None:
            raise NodeError(CanonicalError.CONNECTOR_ERROR, "memory isn't available")
        return memory

    async def _memory_read(self, call: ConnectorCall, policy: Any) -> StepResult:
        memory = self._memory_policy(policy, write=False)
        asked = call.input.get("categories")
        categories = [c for c in (asked or memory["categories"]) if c in memory["categories"]]
        limit = min(
            int(call.input.get("limit") or memory["max_records_per_retrieval"]),
            memory["max_records_per_retrieval"],
        )
        who = {
            "principal_id": call.principal_id,
            "agent_id": policy["agent_id"],
            "categories": categories,
        }
        query = call.input.get("query")
        ranked: list[tuple[Any, float | None]] | None = None
        if isinstance(query, str) and query.strip():
            ranked = await self._recall(call.tenant_id, who, query.strip(), limit)  # type: ignore[arg-type]
        by_meaning = ranked is not None
        if ranked is None:  # no query, or no embeddings: newest first
            found = await self.memory.read(call.tenant_id, limit=limit, **who)  # type: ignore[union-attr,arg-type]
            ranked = [(m, None) for m in found]
        out: dict[str, Any] = {
            "memories": [
                {
                    "id": m.id,
                    "category": m.category,
                    "content": m.content,
                    "source": m.source,
                    "confidence": m.confidence,
                    "created_at": m.created_at.isoformat(),
                    **({"similarity": round(score, 4)} if score is not None else {}),
                }
                for m, score in ranked
            ]
        }
        if query is not None:
            out["by_meaning"] = by_meaning
        return StepResult(out)

    async def _recall(
        self, tenant_id: str, who: dict[str, Any], query: str, limit: int
    ) -> list[tuple[Any, float | None]] | None:
        """Memories ranked by meaning (#220), embedding any not embedded yet (new, or
        corrected since). None when the embedding server can't be used: the caller
        falls back to newest first, and says so (`by_meaning: false`)."""
        from platform_db.memory import Embedded, content_sha256

        from .knowledge.embeddings import EmbeddingsUnavailable

        if self.embeddings is None:
            return None
        model = self.embeddings.profile.name
        store = self.memory
        try:
            missing = await store.unembedded(tenant_id, model=model, **who)  # type: ignore[union-attr]
            if missing:
                vectors = await self.embeddings.embed_documents([text for _, text in missing])
                await store.store_embeddings(  # type: ignore[union-attr]
                    tenant_id,
                    [
                        (mid, Embedded(model, content_sha256(text), tuple(v)))
                        for (mid, text), v in zip(missing, vectors, strict=True)
                    ],
                )
            query_vector = await self.embeddings.embed_query(query)
        except EmbeddingsUnavailable:
            return None
        found = await store.recall(  # type: ignore[union-attr]
            tenant_id, model=model, query_vector=query_vector, limit=limit, **who
        )
        return [(m, score) for m, score in found]

    async def _memory_write(self, call: ConnectorCall, policy: Any) -> StepResult:
        memory = self._memory_policy(policy, write=True)
        req = request_hash(call.connector, call.action, call.input)
        embedded = await self._embedded(str(call.input.get("content", "")))
        try:
            stored = await self.memory.write(  # type: ignore[union-attr]
                call.tenant_id,  # type: ignore[arg-type]
                principal_id=call.principal_id,  # type: ignore[arg-type]
                agent_id=policy["agent_id"],
                category=str(call.input.get("category", "")),
                content=str(call.input.get("content", "")),
                allowed_categories=memory["categories"],
                retention_days=memory["retention_days"],
                source="agent",
                execution_id=call.execution_id,
                node_id=call.node_id,
                operation_id=operation_id(call.execution_id, call.instance, req),
                confidence=call.input.get("confidence"),
                needs_confirmation=bool(call.input.get("needs_confirmation", False)),
                embedding=embedded,
            )
        except CategoryNotAllowed as exc:
            raise _deny(str(exc)) from None
        except ValueError as exc:
            raise _invalid(str(exc)) from None
        return StepResult({"memory_id": stored.id, "status": stored.status})

    async def _embedded(self, content: str) -> Any:
        """The content's vector, to store with the memory; None if it can't be had now
        (recall embeds it later)."""
        from platform_db.memory import Embedded, content_sha256

        from .knowledge.embeddings import EmbeddingsUnavailable

        text = content.strip()
        if self.embeddings is None or not text:
            return None
        try:
            [vector] = await self.embeddings.embed_documents([text])
        except EmbeddingsUnavailable:
            return None
        return Embedded(self.embeddings.profile.name, content_sha256(text), tuple(vector))

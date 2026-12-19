"""The knowledge_search tool: the agent's own documents, through the tool gateway.

Service-only (the standalone copy comes with the agent package). The registered ToolDef
carries the name, description and input schema; the gateway swaps in `runner(...)` for the
call, because the search needs the calling token and the database."""

from collections.abc import Awaitable, Callable
from dataclasses import replace

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag.builder.models import Project
from zerolag.knowledge.retrieval import retrieve_passages
from zerolag.knowledge.scope import scope_for_agent, scope_for_owner
from zerolag.proxy.tokens import AGENT_PURPOSES, ModelToken
from zerolag.runtime.models import AgentRuntime
from zerolag.tools import knowledge_local
from zerolag.tools.registry import ToolContext, ToolResult, register
from zerolag_knowledge.scope import Scope

NAME = knowledge_local.NAME
NOTE = knowledge_local.NOTE
NOT_BUILT_FOR = "This agent wasn't built to use knowledge."
NEEDS_AGENT = "Knowledge needs an agent token."


async def _not_wired(data: dict, ctx: ToolContext) -> ToolResult:
    return ToolResult(ok=False, error=NEEDS_AGENT)


# The same name, description and schema a downloaded agent offers (its own search runs there).
register(replace(knowledge_local.TOOL, run=_not_wired, timeout_s=20))


async def project_id_for(db: AsyncSession, owner_id: str, agent_id: str) -> str | None:
    """Deploy and preview tokens carry the AgentRuntime id (agt_...); resolve it to its
    project, checking the owner. Failing that, a project id counts if it is the owner's, or an
    agent they reach: shared with them for use, or a member of a lead shared with them (a
    person's run of a shared AI employee: the agent's own permissions and knowledge, through
    the agent)."""
    runtime = await db.scalar(
        select(AgentRuntime).where(AgentRuntime.id == agent_id, AgentRuntime.owner_id == owner_id)
    )
    if runtime is not None:
        return runtime.project_id
    project = await db.scalar(select(Project).where(Project.id == agent_id))
    if project is None:
        return None
    from zerolag.employees.who import reaches

    return project.id if await reaches(db, owner_id, project) else None


async def search(
    db: AsyncSession,
    app,
    owner_id: str,
    agent_id: str,
    query: str,
    k: int,
    *,
    everything: bool = False,
) -> dict:
    """`everything`: all of the owner's knowledge bases (the owner's Assistant), else the
    agent's own scope."""
    account_id = owner_id  # whose knowledge graph graph-mode retrieval reads
    if everything:
        scope = await scope_for_owner(db, owner_id)
    else:
        project_id = await project_id_for(db, owner_id, agent_id)
        scope = await scope_for_agent(db, project_id) if project_id else Scope.of([])
        if project_id:
            # The agent's own and attached knowledge is its owner's account, also in a
            # person's run of a shared agent; nothing outside the agent's scope is read.
            account_id = await db.scalar(select(Project.owner_id).where(Project.id == project_id))
    passages, refused = await retrieve_passages(db, app, scope, query, owner_id=account_id, k=k)
    return {"passages": passages, "refused": refused, "note": NOTE}


def runner(
    request: Request, token: ModelToken
) -> Callable[[dict, ToolContext], Awaitable[ToolResult]]:
    owner_id, agent_id, purpose = token.owner_id, token.agent_id, token.purpose

    async def run(data: dict, ctx: ToolContext) -> ToolResult:
        if agent_id is None or purpose not in ("preview", *AGENT_PURPOSES):
            return ToolResult(ok=False, error=NEEDS_AGENT)
        async with request.app.state.sessionmaker() as db:
            result = await search(
                db,
                request.app,
                owner_id,
                agent_id,
                data["query"],
                data["k"],
                everything=purpose in ("assistant", "assistant_outside"),
            )
        return ToolResult(ok=True, result=result)

    return run

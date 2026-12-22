"""One builder turn: the person's message in, the builder's replies out.

The model is called through Zerolag's metered gateway (`builder_client`). Tool calls are
run in order; the turn ends on a turn-ending tool (a question, a valid plan), on a reply
with no tool calls, or at the limits. A failure never escapes as a 500: it becomes a
plain assistant message and the project state is left as it was.

`Project.transcript` holds the Anthropic conversation so later turns continue it. It is
kept valid: every tool_use is answered by a tool_result in the next user message. After a
turn-ending tool, that tool_result is stored at once (as a trailing user message) and the
person's next message is appended to the same user message.
"""

import asyncio
import logging
import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

import anthropic
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from zerolag.accounts.models import User
from zerolag.builder.capabilities import capabilities, capability_text
from zerolag.builder.change import is_built_agent, latest_approved
from zerolag.builder.client import builder_client, helper_refusal
from zerolag.builder.models import Project
from zerolag.builder.prompt import system_prompt
from zerolag.builder.tools import (
    PLAN_MESSAGE,
    TOOLS,
    dispatch,
    is_employee,
    ui_message,
    unshared_names,
)
from zerolag.models_catalog.routing import resolve_model_name
from zerolag.outside import tokens
from zerolag.proxy.limits import COEDITOR_LIMIT_MESSAGE, OWNER_LIMIT_MESSAGE, limit_message
from zerolag.teams import MAX_NEW_MEMBERS
from zerolag.teams.drafts import drafts_of

__all__ = [
    "ERROR_MESSAGE",
    "GAVE_UP_MESSAGE",
    "PLAN_MESSAGE",
    "BusyError",
    "TurnError",
    "WrongStateError",
    "run_turn",
    "turn_running",
]

log = logging.getLogger(__name__)

ERROR_MESSAGE = "Something went wrong on my side — try again."
GAVE_UP_MESSAGE = "I couldn't put the plan together — try rephrasing what you need."
MAX_CALLS = 6
MAX_PRD_RETRIES = 2
MAX_TOKENS = 4000
# A team plan drafts each new member with submit_member_plan before the lead's plan: a model
# call that drafts members doesn't count toward MAX_CALLS, for this many member drafts a turn.
FREE_MEMBER_SUBMITS = MAX_NEW_MEMBERS + 2
TURN_STATES = ("conversing", "prd")
_SKIPPED = "Not run: your turn had already ended."


class TurnError(Exception):
    """A turn that can't start. `str(exc)` is a plain sentence for the person."""

    message = ""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or self.message)


class BusyError(TurnError):
    message = "The builder is still working on your last message."


class WrongStateError(TurnError):
    message = "This plan is approved. Start a new agent to make changes."


class NotSharedError(TurnError):
    message = "That agent wasn't found."  # as `/v1` says it: shared no more, or never


# One lock per project in this process. A second turn while one runs is refused, not queued.
_locks: dict[str, asyncio.Lock] = {}


def turn_running(project_id: str) -> bool:
    lock = _locks.get(project_id)
    return lock is not None and lock.locked()


async def run_turn(
    app: FastAPI,
    db: AsyncSession,
    project: Project,
    user_text: str,
    on_message: Callable[[Project], None] | None = None,
    *,
    collaborator: bool = False,
    author_email: str | None = None,
    actor_user_id: str | None = None,
    via: str | None = None,
    personal_token_id: str | None = None,
    payer_id: str | None = None,
) -> Project:
    """`on_message` makes further changes to the project that are committed together with
    the person's message (before the builder is called). `collaborator`: the person is a
    collaborator on the owner's agent (the builder's tools keep the owner's other knowledge
    and apps from them, and the owner's limit stays theirs). `author_email`: who wrote the
    message, kept on it (a collaborator's; the owner's messages carry none). `actor_user_id`:
    the collaborator, whose turn's spend counts toward the agent's helper allowance. `via`:
    where the message came from (a personal token's turn), kept on the person's message for
    the Studio to show; the model never sees it. `personal_token_id`: the token whose turn
    this is (its spend counts on that token; with a limited reach, the turn sees and puts in a
    team only the agents it reaches, and the members it drafts join that reach; on an agent
    shared with the token's person, the turn is theirs as a co-editor's). `payer_id`: a
    co-editor's turn (with `collaborator`): it is spent on their own account and caps, in their
    time zone, and puts in a team only agents they can edit themselves."""
    if personal_token_id is not None:
        shared = await _shared_token_person(db, project, personal_token_id)
        if shared is not None:  # the token's person co-edits the agent: a co-editor's turn
            collaborator, payer_id, author_email = True, shared.id, shared.email
    lock = _locks.setdefault(project.id, asyncio.Lock())
    if lock.locked():
        raise BusyError()
    try:
        async with lock:
            await db.refresh(project)
            built = await is_built_agent(db, project)  # a built agent takes change requests
            if built:
                from zerolag.generate.build import build_running, busy_message  # import cycle

                if build_running(project.id):
                    raise BusyError(busy_message(project.id))
            if (
                project.status not in TURN_STATES
                and not built
                and not (project.status == "ready" and await is_employee(db, project.id))
            ):  # an AI employee's plan can be changed after approval
                raise WrongStateError()
            snapshot = {a.key: getattr(project, a.key) for a in Project.__mapper__.column_attrs}
            user_message = ui_message("user", user_text)
            if author_email is not None:
                user_message["author"] = author_email
            if via is not None:
                user_message["via"] = via
            drafted: list[str] = []
            try:
                await _run(
                    app,
                    db,
                    project,
                    user_text,
                    user_message,
                    on_message,
                    collaborator,
                    actor_user_id,
                    personal_token_id,
                    drafted,
                    payer_id,
                )
                await db.commit()
            except Exception:
                log.exception("builder turn failed for project %s", project.id)
                await _fail_safe(db, project, snapshot, user_message)
                drafted = []
            if personal_token_id is not None and drafted:
                try:  # the turn is kept already: this never fails it
                    await _drafts_join_reach(db, project, personal_token_id, drafted)
                except Exception:
                    log.exception("drafted members didn't join a token's reach (%s)", project.id)
                    await db.rollback()
            return project
    finally:
        if not lock.locked() and _locks.get(project.id) is lock:
            del _locks[project.id]


async def _shared_token_person(db: AsyncSession, project: Project, token_id: str) -> User | None:
    """The person whose personal token's turn this is, when the agent isn't theirs but shared
    with them (None for their own agent). Their turn is a co-editor's: restricted as one, and
    on their own account. Refuses (`NotSharedError`) when they can't edit it now."""
    from zerolag.orgs.access import share_level  # lazy: orgs imports more of the app
    from zerolag.outside.models import PersonalToken

    token = await db.get(PersonalToken, token_id)
    if token is None or token.owner_id == project.owner_id:
        return None
    person = await db.get(User, token.owner_id)
    if person is None or await share_level(db, person, "agent", project.owner_id, project.id) != (
        "edit"
    ):
        raise NotSharedError()
    return person


async def _drafts_join_reach(
    db: AsyncSession, project: Project, token_id: str, keys: list[str]
) -> None:
    """The members a token's turn drafted (by key) join its reach, after the turn is kept: the
    token can approve and build the team it planned. Commits."""
    drafts = await drafts_of(db, project.id)
    for key in dict.fromkeys(keys):
        if (draft := drafts.get(key)) is not None:
            await tokens.add_agent(db, token_id, draft.id)
    await db.commit()


def _say(project: Project, *messages: dict[str, Any]) -> None:
    project.messages = [*project.messages, *messages]  # reassign: plain JSON column


def _mark_answer(messages: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    """Record the person's reply on the open question, as an option id when it matches."""
    for i in range(len(messages) - 1, -1, -1):
        m = messages[i]
        if m["role"] == "user":
            return messages
        q = m.get("question")
        if q is None:
            continue
        if "answer" in q:
            return messages
        reply = text.strip().lower()
        options = q["options"]
        answer = next(
            (o["id"] for o in options if reply in (o["id"].lower(), o["label"].lower())), text
        )
        return [*messages[:i], {**m, "question": {**q, "answer": answer}}, *messages[i + 1 :]]
    return messages


def _with_user_text(transcript: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    block = {"type": "text", "text": text}
    if transcript and transcript[-1]["role"] == "user":
        last = transcript[-1]
        return [*transcript[:-1], {"role": "user", "content": [*last["content"], block]}]
    return [*transcript, {"role": "user", "content": [block]}]


def _tool_result(tool_use_id: str, content: str, is_error: bool = False) -> dict[str, Any]:
    block = {"type": "tool_result", "tool_use_id": tool_use_id, "content": content}
    if is_error:
        block["is_error"] = True
    return block


# Builder tools whose results list the owner's whole account (all company knowledge, all
# connected apps). On a collaborator's turn the model never sees an earlier turn's copy.
_OWNER_LISTS = frozenset({"list_knowledge", "list_connections", "list_agents", "list_skills"})
_AGENT_LISTS = frozenset({"list_agents"})
LISTED_FOR_OWNER = "Listed earlier for the owner."


NOT_SHARED = "[not shared]"


def _hide_names(text: str, pattern: re.Pattern[str] | None) -> str:
    return pattern.sub(NOT_SHARED, text) if pattern else text


def names_pattern(hidden: Sequence[str]) -> re.Pattern[str] | None:
    """A pattern matching any of `hidden` as a whole word, case-insensitively (longest
    first), or None when there is none."""
    names = sorted({h for h in hidden if h.strip()}, key=len, reverse=True)
    if not names:
        return None
    return re.compile(
        r"(?<!\w)(?:" + "|".join(re.escape(n.strip()) for n in names) + r")(?!\w)",
        re.IGNORECASE,
    )


# Keys of a chat message that are never prose (left as they are by `hide_names_in`).
_NOT_PROSE = frozenset({"id", "role", "author", "kind"})


def hide_names_in(value: Any, pattern: re.Pattern[str] | None) -> Any:
    """A copy of a chat message (or any JSON value) with `pattern`'s names reading
    NOT_SHARED in every string, except its id, role, author and kind."""
    if pattern is None:
        return value
    if isinstance(value, str):
        return _hide_names(value, pattern)
    if isinstance(value, list):
        return [hide_names_in(v, pattern) for v in value]
    if isinstance(value, dict):
        return {k: v if k in _NOT_PROSE else hide_names_in(v, pattern) for k, v in value.items()}
    return value


def _without_owner_lists(
    transcript: list[dict[str, Any]],
    upto: int,
    hidden: Sequence[str] = (),
    lists: frozenset[str] = _OWNER_LISTS,
) -> list[dict[str, Any]]:
    """A copy of `transcript` in which the results of the `lists` calls (list_knowledge,
    list_connections, list_agents, list_skills) in its first `upto` messages read
    LISTED_FOR_OWNER, and `hidden` (the owner's knowledge and
    app names the plan doesn't use) read NOT_SHARED in earlier assistant text.
    The stored transcript is unchanged."""
    pattern = names_pattern(hidden)
    ids = {
        b.get("id")
        for m in transcript[:upto]
        if m.get("role") == "assistant" and isinstance(m.get("content"), list)
        for b in m["content"]
        if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in lists
    }
    if not ids and pattern is None:
        return transcript
    out = []
    for i, m in enumerate(transcript):
        if i < upto and pattern is not None and m.get("role") == "assistant":
            content = m.get("content")
            if isinstance(content, str):
                m = {**m, "content": _hide_names(content, pattern)}
            elif isinstance(content, list):
                m = {
                    **m,
                    "content": [
                        {**b, "text": _hide_names(b["text"], pattern)}
                        if isinstance(b, dict)
                        and b.get("type") == "text"
                        and isinstance(b.get("text"), str)
                        else b
                        for b in content
                    ],
                }
        if i < upto and m.get("role") == "user" and isinstance(m.get("content"), list):
            m = {
                **m,
                "content": [
                    {**b, "content": LISTED_FOR_OWNER}
                    if isinstance(b, dict)
                    and b.get("type") == "tool_result"
                    and b.get("tool_use_id") in ids
                    else b
                    for b in m["content"]
                ],
            }
        out.append(m)
    return out


def _request_extras(app: FastAPI, model_name: str) -> dict[str, Any]:
    model = resolve_model_name(app.state.catalog, model_name)
    if model is not None and model.provider == "anthropic":
        return {"cache_control": {"type": "ephemeral"}}  # cache the growing prefix
    return {}


async def _fail_safe(
    db: AsyncSession, project: Project, snapshot: dict[str, Any], user_message: dict[str, Any]
) -> None:
    """After an unexpected failure: roll back to the last commit and record the plain error.
    If even that fails, leave the project readable in memory. Never raises."""
    error = ui_message("assistant", ERROR_MESSAGE)
    try:
        await db.rollback()
        await db.refresh(project)
        _say(project, error)
        await db.commit()
        return
    except Exception:
        log.exception("could not record the builder error for project %s", project.id)
    try:
        await db.rollback()
    except Exception:
        log.exception("rollback failed for project %s", project.id)
    for key, value in snapshot.items():
        set_committed_value(project, key, value)
    messages = _mark_answer(list(snapshot["messages"]), user_message["text"])
    set_committed_value(project, "messages", [*messages, user_message, error])


async def _run(
    app: FastAPI,
    db: AsyncSession,
    project: Project,
    user_text: str,
    user_message: dict[str, Any],
    on_message: Callable[[Project], None] | None,
    collaborator: bool = False,
    actor_user_id: str | None = None,
    personal_token_id: str | None = None,
    drafted_keys: list[str] | None = None,
    payer_id: str | None = None,
) -> None:
    """Unexpected exceptions propagate to `run_turn`, which handles them. The keys of the
    members drafted in this turn go into `drafted_keys`."""
    project.messages = _mark_answer(list(project.messages), user_text)
    _say(project, user_message)
    earlier = len(project.transcript)  # messages from before this turn
    project.transcript = _with_user_text(list(project.transcript), user_text)
    if on_message is not None:
        on_message(project)
    await db.commit()  # the person's message is kept whatever happens next

    caps = capability_text(capabilities(app.state.catalog, app.state.provider_keys))
    owner = await db.get(User, project.owner_id)
    # A co-editor's turn: their account pays, their time zone, their reach for a team.
    editor = await db.get(User, payer_id) if payer_id is not None else None
    person = editor or owner
    built_template = None
    if await is_built_agent(db, project):
        approved = await latest_approved(db, project.id)
        built_template = approved.data["template"] if approved else None
    system = system_prompt(
        caps, timezone=(person.timezone if person else None) or "UTC", built_template=built_template
    )
    model = app.state.settings.builder_model
    extras = _request_extras(app, model)
    replied = False
    hidden = await unshared_names(db, project) if collaborator else []
    reach = await tokens.limited_reach(db, personal_token_id)
    # a token with a chosen list: agents listed earlier may be out of its reach
    narrowed = await tokens.narrowed(db, personal_token_id)
    try:
        async with builder_client(
            app,
            db,
            payer_id or project.owner_id,
            agent_id=project.id if actor_user_id is not None else None,
            actor_user_id=actor_user_id,
            personal_token_id=personal_token_id,
        ) as client:
            calls = invalid = member_submits = 0
            while True:
                if calls == MAX_CALLS or invalid > MAX_PRD_RETRIES:
                    _say(project, ui_message("assistant", GAVE_UP_MESSAGE))
                    return
                calls += 1
                response = await client.messages.create(
                    model=model,
                    max_tokens=MAX_TOKENS,
                    system=system,
                    tools=TOOLS,
                    messages=(
                        _without_owner_lists(project.transcript, earlier, hidden)
                        if collaborator
                        # agents listed earlier may be out of the token's reach
                        else _without_owner_lists(project.transcript, earlier, (), _AGENT_LISTS)
                        if narrowed
                        else project.transcript
                    ),
                    **extras,
                )
                blocks: list[dict[str, Any]] = []
                results: list[dict[str, Any]] = []
                ended = False
                for b in response.content:
                    if b.type == "text":
                        if not b.text.strip():
                            continue  # the API rejects empty text blocks on later turns
                        blocks.append({"type": "text", "text": b.text})
                        if not ended:
                            _say(project, ui_message("assistant", b.text.strip()))
                            replied = True
                    elif b.type == "tool_use":
                        blocks.append(
                            {"type": "tool_use", "id": b.id, "name": b.name, "input": b.input}
                        )
                        if ended:
                            results.append(_tool_result(b.id, _SKIPPED, is_error=True))
                            continue
                        outcome = await dispatch(
                            b.name,
                            b.input,
                            db=db,
                            project=project,
                            app=app,
                            collaborator=collaborator,
                            reach=reach,
                            editor=editor,
                        )
                        if (
                            b.name == "submit_member_plan"
                            and not outcome.is_error
                            and drafted_keys is not None
                            and isinstance(b.input, dict)
                        ):
                            drafted_keys.append(str(b.input.get("key")))
                        results.append(_tool_result(b.id, outcome.result, outcome.is_error))
                        if outcome.messages:
                            _say(project, *outcome.messages)
                            replied = True
                        invalid += outcome.invalid
                        ended = ended or outcome.ends_turn
                drafted = sum(
                    1
                    for b in response.content
                    if b.type == "tool_use" and b.name == "submit_member_plan"
                )
                member_submits += drafted
                if drafted and member_submits <= FREE_MEMBER_SUBMITS:
                    calls -= 1  # drafting a team's members doesn't use up the turn
                turn = [{"role": "assistant", "content": blocks}] if blocks else []
                if results:
                    turn.append({"role": "user", "content": results})
                project.transcript = [*project.transcript, *turn]
                if ended:
                    return
                if not results:
                    if not replied:
                        _say(project, ui_message("assistant", GAVE_UP_MESSAGE))
                    return
    except anthropic.RateLimitError as exc:
        if (refused := helper_refusal(exc)) is not None:
            message = refused  # the collaborator's own limit, shown as it is
        elif payer_id is not None:  # the co-editor's own limit: no amount for either to read
            message = await _cap_message(app, db, payer_id)
            if message != ERROR_MESSAGE:
                message = COEDITOR_LIMIT_MESSAGE
        else:
            message = await _cap_message(app, db, project.owner_id)
            if collaborator and message != ERROR_MESSAGE:  # the owner's limit stays theirs
                message = OWNER_LIMIT_MESSAGE
        _say(project, ui_message("assistant", message))
    except anthropic.APIError:
        log.warning("builder model call failed for project %s", project.id, exc_info=True)
        _say(project, ui_message("assistant", ERROR_MESSAGE))


async def _cap_message(app: FastAPI, db: AsyncSession, owner_id: str) -> str:
    """The spending refusal (with the admin contact) when a limit is what refused the call;
    otherwise (a provider rate limit passed through) the generic error. Never raises."""
    try:
        user = await db.get(User, owner_id)
        if message := await limit_message(db, user, app.state.settings, datetime.now(UTC)):
            return message
    except Exception:
        log.exception("could not check the daily cap for %s", owner_id)
    return ERROR_MESSAGE

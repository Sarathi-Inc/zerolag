"""The commit gate: browser actions that commit wait for the owner's approval.

In code, before the Playwright action runs (never left to the prompt). An action commits when:
(a) it submits a form: Enter in a field inside a form, or a click (or Enter or Space) on a
    submit-type element or on a button inside a form;
(b) it clicks (or presses Enter or Space on) an element whose accessible name holds a commit
    word, whole word and case-insensitive, matched on the full name, not the shown one;
(c) it picks an option in a `select` inside a form (some forms send on change).

With a saved login, opening an address whose path or query holds a commit word (unsubscribe,
delete, logout…) is gated too: a GET can commit on a site you're logged in to.

A gated step becomes a plan 2 approval with one item (app `browser`, action `browser_commit`)
and the page screenshot, taken before the approval is created so the person sees it. It expires
at the run's deadline. Standing permissions never apply. The run waits through
`wait_for_decision`, then performs the step itself on approval; the executor never runs it.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import unquote_plus, urlsplit

from sqlalchemy import update

from zerolag.browser.loop import Action, Allow, Deny, GateResult, LoopContext, Wait
from zerolag.browser.snapshot import Element
from zerolag.config import Settings
from zerolag.connections import approvals
from zerolag.connections.approvals import ApprovalError, ItemIn
from zerolag.connections.models import Approval, ApprovalItem

Risk = Literal["write", "send", "delete", "pay"]
Decision = Literal["approved", "declined", "expired"]

APP = approvals.BROWSER_APP
ACTION = "browser_commit"
MASK = "•••"
MAX_NAME = 120

# (pattern, risk). Phrases allow a space or hyphen between their words.
_WORDS: list[tuple[str, Risk]] = [
    ("buy", "pay"),
    ("purchase", "pay"),
    ("order", "pay"),
    ("pay", "pay"),
    (r"check[\s-]?out", "pay"),
    ("transfer", "pay"),
    ("delete", "delete"),
    ("remove", "delete"),
    (r"cancel[\s-]+subscription", "delete"),
    ("send", "send"),
    ("post", "send"),
    ("publish", "send"),
    ("submit", "write"),
    ("confirm", "write"),
    ("book", "write"),
    ("reserve", "write"),
    (r"sign[\s-]?up", "write"),
    ("apply", "write"),
    ("unsubscribe", "delete"),
    (r"log[\s-]?out", "write"),
    (r"sign[\s-]?out", "write"),
    ("approve", "write"),
    ("accept", "write"),
]
_COMMIT = [(re.compile(rf"\b{p}\b", re.IGNORECASE), r) for p, r in _WORDS]
# Words in an address (path or query) that make a GET commit when a login is in use.
_URL_WORDS: list[tuple[str, Risk]] = [
    ("pay", "pay"),
    ("buy", "pay"),
    ("order", "pay"),
    (r"check ?out", "pay"),
    ("transfer", "pay"),
    ("delete", "delete"),
    ("remove", "delete"),
    ("cancel", "delete"),
    ("unsubscribe", "delete"),
    ("send", "send"),
    ("publish", "send"),
    ("confirm", "write"),
    ("approve", "write"),
    ("accept", "write"),
    (r"log ?out", "write"),
    (r"sign ?out", "write"),
]
_URL_COMMIT = [(re.compile(rf"\b{p}\b"), r) for p, r in _URL_WORDS]
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_NON_WORD = re.compile(r"[^a-z0-9]+")
_RANK: dict[str, int] = {"write": 1, "send": 2, "delete": 3, "pay": 4}
_ENTER = {"enter", "numpadenter", "return"}
_ACTIVATE = _ENTER | {"space", " "}


def _keys(action: Action) -> set[str]:
    """The keys in a press, lower-cased: "Control+Enter" -> {"control", "enter"}."""
    text = action.text or "Enter"  # the loop presses Enter when no key is given
    if text == " ":
        return {"space"}
    return {k.strip().lower() for k in text.split("+") if k.strip()}


def commit_word_risk(name: str) -> Risk | None:
    """The highest risk among the commit words in an accessible name, else None."""
    found: Risk | None = None
    for pattern, risk in _COMMIT:
        if pattern.search(name or "") and (found is None or _RANK[risk] > _RANK[found]):
            found = risk
    return found


def _url_words(raw: str) -> str:
    """The address's path and query as lower-case words: "/api/deleteItem?x=sign-out" ->
    " api delete item x sign out "."""
    try:
        parts = urlsplit(raw.strip())
    except ValueError:
        return ""
    text = f"{parts.path} {parts.query}"
    for _ in range(3):  # percent-encoding, even twice
        decoded = unquote_plus(text)
        if decoded == text:
            break
        text = decoded
    return " " + _NON_WORD.sub(" ", _CAMEL.sub(" ", text).lower()) + " "


def url_commit(raw: str) -> tuple[Risk, str] | None:
    """The highest risk among the commit words in an address's path or query, and the word."""
    words = _url_words(raw)
    found: tuple[Risk, str] | None = None
    for pattern, risk in _URL_COMMIT:
        m = pattern.search(words)
        if m and (found is None or _RANK[risk] > _RANK[found[0]]):
            found = (risk, m.group(0))
    return found


def _submit_like(element: Element) -> bool:
    """Activating it submits a form: a submit or image input, or a button inside a form."""
    is_submit = (element.type or "").lower() in ("submit", "image")
    return is_submit or (element.in_form and element.role == "button")


def _submits(action: Action, element: Element) -> bool:
    if action.kind == "press":
        keys = _keys(action)
        if element.in_form and keys & _ENTER:
            return True
        return bool(keys & _ACTIVATE) and _submit_like(element)
    if action.kind == "click":
        return _submit_like(element)
    return False


def _activates(action: Action) -> bool:
    return action.kind == "click" or (action.kind == "press" and bool(_keys(action) & _ACTIVATE))


def classify(action: Action, element: Element) -> Risk | None:
    """None when the action doesn't commit, else its risk (write, send, delete or pay)."""
    named = commit_word_risk(element.match_name) if _activates(action) else None
    if _submits(action, element):
        return named or "write"
    if action.kind == "select" and element.in_form:
        return "write"
    return named


def _verb(action: Action, element: Element) -> str:
    if action.kind == "press" and element.in_form and _keys(action) & _ENTER:
        return "submit"
    if action.kind == "select":
        return "select"
    return "click" if action.kind == "click" else "press"


def _where(ctx: LoopContext) -> tuple[str, str]:
    url = ctx.snapshot.url if ctx.snapshot is not None else ""
    host, _, path = url.partition("/")
    return host, "/" + path


def _short(name: str) -> str:
    name = " ".join((name or "").split())
    return name if len(name) <= MAX_NAME else name[: MAX_NAME - 1] + "…"


def step_item(ctx: LoopContext, action: Action, element: Element, risk: Risk, shot) -> ItemIn:
    host, path = _where(ctx)
    name = _short(element.name) or element.role or "element"
    label = f"{_verb(action, element)} “{name}” on {host or 'the page'}"
    args: dict[str, Any] = {
        "host": host,
        "path": path,
        "element": f"{element.role} “{name}”",
        "kind": action.kind,
    }
    if action.text:
        args["text"] = MASK if (element.type or "").lower() == "password" else action.text
    return ItemIn(APP, ACTION, risk, args, label, screenshot=shot)


def open_item(url: str, risk: Risk, word: str, shot) -> ItemIn:
    """An `open` of a committing address with a login in use: host and path only."""
    try:
        parts = urlsplit(url.strip())
        host, path = (parts.hostname or "").lower(), parts.path or "/"
    except ValueError:
        host, path = "", "/"
    args: dict[str, Any] = {"host": host, "path": path, "kind": "open", "word": word}
    return ItemIn(APP, ACTION, risk, args, f"Open {host}{path}", screenshot=shot)


def make_gate(
    sessionmaker: Any,
    *,
    owner_id: str,
    agent_id: str | None,
    token_id: str | None,
    deadline: datetime,
    settings: Settings | None = None,
) -> Callable[[LoopContext, Action, Element], Awaitable[GateResult]]:
    """The loop's gate for one run. `deadline` is the run's end (its minutes): a gated step's
    approval expires then, never later."""
    ask = _asker(
        sessionmaker,
        owner_id=owner_id,
        agent_id=agent_id,
        token_id=token_id,
        deadline=deadline,
        settings=settings,
    )

    async def gate(ctx: LoopContext, action: Action, element: Element) -> GateResult:
        risk = classify(action, element)
        if risk is None:
            return Allow()
        shot = await ctx.screenshot()  # before the approval, so the person sees it
        return await ask(step_item(ctx, action, element, risk, shot), ctx.goal)

    return gate


def make_open_gate(
    sessionmaker: Any,
    *,
    owner_id: str,
    agent_id: str | None,
    token_id: str | None,
    deadline: datetime,
    settings: Settings | None = None,
) -> Callable[[LoopContext, str], Awaitable[GateResult]]:
    """For a run with a saved login: an `open` (or the start page) whose address holds a
    commit word waits for the owner, with a screenshot of the current page."""
    ask = _asker(
        sessionmaker,
        owner_id=owner_id,
        agent_id=agent_id,
        token_id=token_id,
        deadline=deadline,
        settings=settings,
    )

    async def gate(ctx: LoopContext, url: str) -> GateResult:
        found = url_commit(url)
        if found is None:
            return Allow()
        risk, word = found
        shot = await ctx.screenshot()
        return await ask(open_item(url, risk, word, shot), ctx.goal)

    return gate


def _summary(goal: str, label: str) -> str:
    """The card's summary: the job's goal first, so similar steps from different jobs are told
    apart, then the step. Agent-written, so Studio shows it as the agent's words."""
    goal = " ".join(goal.split())
    if len(goal) > 200:
        goal = goal[:199] + "…"
    return f"{goal} — {label}" if goal else f"Browser job: {label}"


def _asker(
    sessionmaker: Any,
    *,
    owner_id: str,
    agent_id: str | None,
    token_id: str | None,
    deadline: datetime,
    settings: Settings | None,
) -> Callable[[ItemIn, str], Awaitable[GateResult]]:
    async def ask(item: ItemIn, goal: str = "") -> GateResult:
        try:
            async with sessionmaker() as db:
                approval = await approvals.create(
                    db,
                    owner_id=owner_id,
                    agent_id=agent_id,
                    token_id=token_id,
                    summary=_summary(goal, item.label),
                    items=[item],
                    settings=settings,
                    expires_at=deadline,
                )
                approval_id = approval.id
                await db.commit()
        except ApprovalError as exc:
            return Deny(str(exc))
        return Wait(approval_id)

    return ask


def _now() -> datetime:
    return datetime.now(UTC)


async def wait_for_decision(
    sessionmaker: Any,
    owner_id: str,
    approval_id: str,
    deadline: datetime,
    poll_s: float = 2,
    *,
    clock: Callable[[], datetime] = _now,
) -> Decision:
    """Poll the owner's decision on a browser step until the run's deadline.

    approved (or partly approved) -> "approved": the step is marked done for the run to perform;
    rejected -> "declined"; past the deadline, expired or gone -> "expired" (a still-pending
    approval is expired then, so it can't be approved after the run has ended).
    """
    while True:
        async with sessionmaker() as db:
            a = await approvals.get_for_owner(db, owner_id, approval_id)
            status = None if a is None else a.status
            if status in ("approved", "partly_approved", "done"):
                await _hand_to_run(db, approval_id)
                await db.commit()
                return "approved"
            if status == "rejected":
                return "declined"
            if status != "pending":
                return "expired"
            left = (deadline - clock()).total_seconds()
            if left <= 0:
                await _expire(db, approval_id)
                await db.commit()
                return "expired"
        await asyncio.sleep(max(0.0, min(poll_s, left)))


async def _hand_to_run(db: Any, approval_id: str) -> None:
    """The run performs the approved step now: close the item and the approval."""
    await db.execute(
        update(ApprovalItem)
        .where(
            ApprovalItem.approval_id == approval_id,
            ApprovalItem.app == APP,
            ApprovalItem.selected.is_(True),
            ApprovalItem.status == "pending",
        )
        .values(status="ok", started_at=_now())
    )
    await db.execute(
        update(Approval)
        .where(Approval.id == approval_id, Approval.status.in_(("approved", "partly_approved")))
        .values(status="done")
    )


async def _expire(db: Any, approval_id: str) -> None:
    ids = (
        await db.scalars(
            update(Approval)
            .where(Approval.id == approval_id, Approval.status == "pending")
            .values(status="expired")
            .returning(Approval.id)
        )
    ).all()
    if ids:
        await db.execute(
            update(ApprovalItem)
            .where(ApprovalItem.approval_id == approval_id, ApprovalItem.status == "pending")
            .values(status="skipped", selected=False)
        )

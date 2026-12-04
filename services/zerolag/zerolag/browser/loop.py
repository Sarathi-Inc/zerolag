"""The browser driving loop: snapshot, ask the model for one tool call, check it, act.

Each step:
1. the caller's `checkpoint` (Task 4: the daily cap, a live-view takeover pause);
2. a snapshot of the page (numbered refs);
3. one model call through `call_model` (Zerolag's metered gateway path in production);
4. for `act`: the ref must be on the current page and a press must name an allowed key; the
   element is re-read in the page (role, full name, type, form, address) and must still be
   what was snapshotted; then the commit gate decides (Allow, Wait for the person's approval,
   or Deny); right before the action runs, the element is re-read again.

The gate is code, not prompt: an injected "click Buy now" that the model obeys still goes
through it. Page content only ever reaches the model inside the untrusted data wrapper.
`open` accepts only public http(s) addresses (plan 1's public-host check).
"""

import asyncio
import inspect
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from zerolag.browser import prompt
from zerolag.browser.snapshot import Element, Snapshot, recheck, snapshot
from zerolag.tools.public_fetch import (
    NOT_PUBLIC,
    FetchFailed,
    NotPublic,
    _check_url,
    _resolve,
    system_resolver,
)

log = logging.getLogger(__name__)

MAX_STEPS = 60
SHOT_QUALITY = 60
SHOT_MAX_BYTES = 300_000
_SHOT_FALLBACKS = (SHOT_QUALITY, 40, 25)
MAX_HISTORY = 20
MAX_TYPED = 2_000
MAX_ANSWER = 8_000

STUCK = "I need you to take over in the live view."
DECLINED = "You declined this step."
OUT_OF_TIME = "The browser job ran out of time."
STEP_LIMIT = "The browser job used all its steps."
MODEL_DOWN = "The model service didn't answer. Try again."
PAGE_FAILED = "That didn't work on the page."
OPEN_FAILED = "That page didn't open."
NO_PASSWORD = "Passwords are typed by the person in the live view. Use need_person."
NO_TOOL = "Call exactly one of the tools."
PAGE_CHANGED = "The page changed; I'll look again."
PRESS_KEYS = (
    "Enter",
    "Tab",
    "Escape",
    "Backspace",
    "Delete",
    "Space",
    "ArrowUp",
    "ArrowDown",
    "ArrowLeft",
    "ArrowRight",
    "PageUp",
    "PageDown",
    "Home",
    "End",
)
BAD_KEY = (
    "That key can't be pressed. Press one key: Enter, Tab, Escape, Backspace, Delete, Space, "
    "ArrowUp, ArrowDown, ArrowLeft, ArrowRight, PageUp, PageDown, Home or End."
)
_KEY_NAMES = {k.lower(): k for k in PRESS_KEYS}
_KEY_ALIASES = {"\n": "Enter", "\r": "Enter", "\r\n": "Enter", "return": "Enter", " ": "Space"}


def press_key(text: str) -> str | None:
    """The allowed key `text` names (aliases normalised), else None. Combos never pass."""
    if not isinstance(text, str):
        return None
    if text in _KEY_ALIASES:
        return _KEY_ALIASES[text]
    name = text.strip().lower()
    return _KEY_ALIASES.get(name) or _KEY_NAMES.get(name)


Status = Literal["done", "needs_you", "out_of_time", "step_limit", "stopped", "error"]
Decision = Literal["approved", "declined", "expired"]


class Page(Protocol):
    """What the loop needs from a browser page. `PlaywrightPage` adapts a real one; tests
    use a pure fake. Actions name elements by the snapshot's ref."""

    async def goto(self, url: str) -> None: ...
    async def evaluate(self, script: str) -> Any: ...
    async def click(self, ref: int) -> None: ...
    async def fill(self, ref: int, text: str) -> None: ...
    async def select(self, ref: int, option: str) -> None: ...
    async def press(self, ref: int, key: str) -> None: ...
    async def screenshot(self, quality: int) -> bytes: ...
    def url(self) -> str: ...


@dataclass(frozen=True)
class Action:
    kind: Literal["click", "type", "select", "press"]
    ref: int
    text: str = ""


@dataclass(frozen=True)
class Allow:
    pass


@dataclass(frozen=True)
class Wait:
    approval_id: str


@dataclass(frozen=True)
class Deny:
    reason: str


GateResult = Allow | Wait | Deny


class ModelError(Exception):
    """The model call failed. `sentence` is plain and safe to show (e.g. the cap sentence)."""

    def __init__(self, sentence: str = MODEL_DOWN):
        super().__init__(sentence)
        self.sentence = sentence


# (model, system, messages, tools) -> the reply's content blocks, Anthropic Messages shape:
# [{"type": "text", ...}, {"type": "tool_use", "id", "name", "input"}].
ModelCaller = Callable[[str, str, list[dict], list[dict]], Awaitable[list[dict]]]
Gate = Callable[["LoopContext", Action, Element], "GateResult | Awaitable[GateResult]"]
OpenGate = Callable[["LoopContext", str], Awaitable[GateResult]]


@dataclass
class LoopContext:
    goal: str
    page: Page
    call_model: ModelCaller
    model: str  # settings.browser_model
    gate: Gate
    wait_for_decision: Callable[[str], Awaitable[Decision]]
    start_url: str | None = None
    max_steps: int = MAX_STEPS
    minutes: float = 15
    owner_id: str | None = None
    run_id: str | None = None
    clock: Callable[[], float] = time.monotonic
    resolver: Callable[[str], Any] = system_resolver
    # Awaited before each step and each action; a sentence stops the run (the cap). Task 4
    # also blocks in it while the person has taken over, so the loop never acts meanwhile.
    checkpoint: Callable[[], Awaitable[str | None]] | None = None
    # need_person: with this, the loop waits for the person ("resumed" continues; anything
    # else stops). Without it, the loop ends with status needs_you.
    wait_for_person: Callable[[str], Awaitable[str]] | None = None
    # With a saved login: decides on each `open` and the start page (an address with a commit
    # word waits for the person). None: opening never asks.
    open_gate: OpenGate | None = None
    # Filled by the loop.
    snapshot: Snapshot | None = None
    screenshots: list[bytes] = field(default_factory=list)
    _deadline: float = 0.0

    def seconds_left(self) -> float:
        return self._deadline - self.clock()

    async def screenshot(self) -> bytes | None:
        """A JPEG (quality 60, at most 300 KB) for a gated step or need_person, else None."""
        return await take_screenshot(self.page, self)


@dataclass
class LoopResult:
    status: Status
    message: str = ""  # a plain sentence for the person
    answer: str | None = None
    steps: int = 0
    extracted: list[dict] = field(default_factory=list)  # [{"what", "text"}], page data
    approval_ids: list[str] = field(default_factory=list)
    screenshot: bytes | None = None  # the latest one (need_person or a gated step)
    history: list[str] = field(default_factory=list)


async def take_screenshot(page: Page, ctx: LoopContext | None = None) -> bytes | None:
    for quality in _SHOT_FALLBACKS:
        try:
            shot = await page.screenshot(quality)
        except Exception:  # noqa: BLE001 - a missing preview never stops the run
            log.warning("browser screenshot failed")
            return None
        if len(shot) <= SHOT_MAX_BYTES:
            if ctx is not None:
                ctx.screenshots.append(shot)
            return shot
    return None


async def _maybe(value):
    return await value if inspect.isawaitable(value) else value


async def check_open(url: str, resolver) -> str | None:
    """None if `url` may be opened, else the sentence. http/https on public hosts only."""
    if not isinstance(url, str) or not url.strip():
        return "That isn't a valid web address."
    try:
        _, host, literal = _check_url(url.strip())
        if literal is None:
            await _resolve(resolver, host)
    except NotPublic:
        return NOT_PUBLIC
    except FetchFailed as exc:
        return str(exc)
    return None


def _landed_ok(url: str) -> bool:
    """After a navigation: the page is still on an http(s) public-looking address."""
    if url in ("", "about:blank"):
        return True
    try:
        _check_url(url)
    except (NotPublic, FetchFailed):
        return False
    return True


def _ref(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _tool_call(blocks: list[dict]) -> tuple[str, dict] | None:
    for block in blocks or []:
        if isinstance(block, dict) and block.get("type") == "tool_use":
            data = block.get("input")
            return str(block.get("name") or ""), data if isinstance(data, dict) else {}
    return None


def _describe(el: Element) -> str:
    return f'[{el.ref}] {el.role} "{el.name}"'


class _Stop(Exception):
    def __init__(self, status: Status, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


async def _guard_landing(ctx: LoopContext) -> str | None:
    """If an action or open landed somewhere not allowed, leave it."""
    try:
        here = ctx.page.url()
    except Exception:  # noqa: BLE001
        return None
    if _landed_ok(here):
        return None
    try:
        await ctx.page.goto("about:blank")
    except Exception:  # noqa: BLE001
        log.warning("browser could not leave a refused page")
    return NOT_PUBLIC


async def _open(ctx: LoopContext, url: str, result: LoopResult) -> str:
    refused = await check_open(url, ctx.resolver)
    if refused:
        return refused
    if ctx.open_gate is not None:
        shots = len(ctx.screenshots)
        stopped = await _decided(ctx, await ctx.open_gate(ctx, url.strip()), result, shots)
        if stopped is not None:
            return stopped
    try:
        await ctx.page.goto(url.strip())
    except Exception:  # noqa: BLE001
        return OPEN_FAILED
    return await _guard_landing(ctx) or "Opened."


async def _run_action(page: Page, action: Action) -> None:
    if action.kind == "click":
        await page.click(action.ref)
    elif action.kind == "type":
        await page.fill(action.ref, action.text)
    elif action.kind == "select":
        await page.select(action.ref, action.text)
    else:
        await page.press(action.ref, action.text)


async def _changed(ctx: LoopContext, element: Element) -> bool:
    """True unless the element at its ref, and the page's address, are still what the gate
    judged: role, full accessible name, type and form membership, host and path."""
    judged_url = ctx.snapshot.url if ctx.snapshot is not None else ""
    try:
        url, now = await recheck(ctx.page, element.ref)
    except Exception:  # noqa: BLE001 - an element we can't re-read is never acted on
        return True
    if now is None or url != judged_url:
        return True
    return (now.role, now.match_name, now.type, now.in_form) != (
        element.role,
        element.match_name,
        element.type,
        element.in_form,
    )


async def _decided(
    ctx: LoopContext, verdict: GateResult, result: LoopResult, shots: int
) -> str | None:
    """None to go ahead (allowed, or approved); else the sentence for the model. Raises _Stop
    when the approval ran out with the run's time."""
    if isinstance(verdict, Allow):
        return None
    if isinstance(verdict, Deny):
        return verdict.reason
    if not isinstance(verdict, Wait):
        return PAGE_FAILED  # an unknown verdict never acts
    result.approval_ids.append(verdict.approval_id)
    if len(ctx.screenshots) > shots:  # the one taken for this step
        result.screenshot = ctx.screenshots[-1]
    decision = await _await_decision(ctx, verdict.approval_id)
    if decision == "declined":
        return DECLINED
    if decision != "approved":
        raise _Stop("out_of_time", OUT_OF_TIME)
    await _checkpoint(ctx)
    return None


async def _checkpoint(ctx: LoopContext) -> None:
    if ctx.seconds_left() <= 0:
        raise _Stop("out_of_time", OUT_OF_TIME)
    if ctx.checkpoint is not None:
        sentence = await ctx.checkpoint()
        if sentence:
            raise _Stop("stopped", sentence)
        if ctx.seconds_left() <= 0:
            raise _Stop("out_of_time", OUT_OF_TIME)


async def _act(ctx: LoopContext, data: dict, result: LoopResult) -> str:
    snap = ctx.snapshot
    assert snap is not None
    kind = data.get("kind")
    if kind not in prompt.ACTION_KINDS:
        return "kind must be click, type, select or press."
    ref = _ref(data.get("ref"))
    if ref is None or ref not in snap.refs:
        return f"There's no element [{data.get('ref')}] on the page. Use a ref from the list."
    element = snap.refs[ref]
    text = data.get("text")
    text = text if isinstance(text, str) else ""
    label = f"{kind} {_describe(element)}"
    if kind in ("type", "select") and not text:
        return f"{kind} needs text."
    if kind == "type" and element.type == "password":
        return NO_PASSWORD
    if kind == "press":
        key = press_key(text)
        if key is None:
            return f"{label}: {BAD_KEY}"
        text = key
    action = Action(kind=kind, ref=ref, text=text[:MAX_TYPED])

    if await _changed(ctx, element):  # what the gate judges is what the page has now
        return f"{label}: {PAGE_CHANGED}"
    shots = len(ctx.screenshots)
    verdict = await _maybe(ctx.gate(ctx, action, element))
    if isinstance(verdict, Wait) and len(ctx.screenshots) == shots:
        await ctx.screenshot()  # the gate didn't take one: the person sees one
    stopped = await _decided(ctx, verdict, result, shots)
    if stopped is not None:
        return f"{label}: {stopped}"
    if await _changed(ctx, element):  # again: the page may have moved while we waited
        return f"{label}: {PAGE_CHANGED}"

    try:
        await _run_action(ctx.page, action)
    except Exception:  # noqa: BLE001 - page errors are plain sentences for the model
        return f"{label}: {PAGE_FAILED}"
    return f"{label}: " + (await _guard_landing(ctx) or "done.")


async def _await_decision(ctx: LoopContext, approval_id: str) -> Decision:
    left = ctx.seconds_left()
    if left <= 0:
        return "expired"
    try:
        async with asyncio.timeout(left):
            decision = await ctx.wait_for_decision(approval_id)
    except TimeoutError:
        return "expired"
    return decision if decision in ("approved", "declined") else "expired"


async def _need_person(ctx: LoopContext, why: str, result: LoopResult) -> str:
    result.screenshot = await ctx.screenshot() or result.screenshot
    if ctx.wait_for_person is None:
        raise _Stop("needs_you", STUCK)
    outcome = await ctx.wait_for_person(why)
    if outcome != "resumed":
        raise _Stop("stopped", outcome if isinstance(outcome, str) and outcome else STUCK)
    return "The person finished in the live view."


async def run_loop(ctx: LoopContext) -> LoopResult:
    ctx._deadline = ctx.clock() + ctx.minutes * 60
    result = LoopResult(status="error")
    history = result.history
    try:
        if ctx.start_url:
            await _checkpoint(ctx)
            outcome = await _open(ctx, ctx.start_url, result)
            if outcome != "Opened.":
                return _end(result, "error", outcome)
            history.append("open the start page: Opened.")
        show_text: str | None = None
        while True:
            if result.steps >= ctx.max_steps:
                return _end(result, "step_limit", STEP_LIMIT)
            await _checkpoint(ctx)
            try:
                ctx.snapshot = snap = await snapshot(ctx.page)
            except Exception:  # noqa: BLE001
                return _end(result, "error", PAGE_FAILED)
            message = prompt.user_message(
                ctx.goal, history[-MAX_HISTORY:], snap, visible_text=show_text
            )
            show_text = None
            result.steps += 1
            try:
                blocks = await ctx.call_model(
                    ctx.model, prompt.SYSTEM, [{"role": "user", "content": message}], prompt.TOOLS
                )
            except ModelError as exc:
                return _end(result, "error", exc.sentence)
            call = _tool_call(blocks)
            if call is None:
                history.append(NO_TOOL)
                continue
            name, data = call
            if name == "done":
                answer = data.get("answer")
                result.answer = str(answer)[:MAX_ANSWER] if answer is not None else ""
                return _end(result, "done", "")
            if name == "need_person":
                why = str(data.get("why") or "")[:500]
                history.append(f"need_person: {await _need_person(ctx, why, result)}")
            elif name == "open":
                history.append(f"open: {await _open(ctx, data.get('url'), result)}")
            elif name == "extract":
                what = str(data.get("what") or "")[:200]
                result.extracted.append({"what": what, "text": snap.visible_text})
                show_text = snap.visible_text
                history.append(f'extract "{what}": the visible text is in the page data below.')
            elif name == "act":
                history.append(await _act(ctx, data, result))
            else:
                history.append(NO_TOOL)
    except _Stop as stop:
        return _end(result, stop.status, stop.message)


def _end(result: LoopResult, status: Status, message: str) -> LoopResult:
    result.status = status
    result.message = message
    return result


class PlaywrightPage:
    """Adapts a Playwright async `Page` (connected over CDP) to the loop's `Page`."""

    ACTION_TIMEOUT_MS = 10_000
    NAV_TIMEOUT_MS = 30_000

    def __init__(self, page: Any) -> None:
        self._page = page

    def _el(self, ref: int):
        return self._page.locator(f'[data-zl-ref="{int(ref)}"]').first

    async def _settle(self) -> None:
        try:
            await self._page.wait_for_load_state("domcontentloaded", timeout=5_000)
        except Exception:  # noqa: BLE001 - a page that keeps loading is still usable
            log.debug("browser page still loading after an action")

    async def goto(self, url: str) -> None:
        await self._page.goto(url, wait_until="domcontentloaded", timeout=self.NAV_TIMEOUT_MS)

    async def evaluate(self, script: str) -> Any:
        return await self._page.evaluate(script)

    async def click(self, ref: int) -> None:
        await self._el(ref).click(timeout=self.ACTION_TIMEOUT_MS)
        await self._settle()

    async def fill(self, ref: int, text: str) -> None:
        await self._el(ref).fill(text, timeout=self.ACTION_TIMEOUT_MS)

    async def select(self, ref: int, option: str) -> None:
        el = self._el(ref)
        try:
            await el.select_option(label=option, timeout=self.ACTION_TIMEOUT_MS)
        except Exception:  # noqa: BLE001 - fall back to the option's value
            await el.select_option(value=option, timeout=self.ACTION_TIMEOUT_MS)

    async def press(self, ref: int, key: str) -> None:
        await self._el(ref).press(key, timeout=self.ACTION_TIMEOUT_MS)
        await self._settle()

    async def screenshot(self, quality: int) -> bytes:
        return await self._page.screenshot(type="jpeg", quality=quality)

    def url(self) -> str:
        return self._page.url

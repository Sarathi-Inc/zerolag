"""Level 9 hand-off evals: `python -m zerolag.evals.handoffs [--case ID]`.

Real model calls through Zerolag's gateway (about $0.50 a run). Like the loop evals it uses its
own database (ZEROLAG_EVAL_DATABASE_URL, default `zerolag_eval`), recreates its tables and
refuses the dev database; the job runtime keeps its DBOS records in `<eval database>_dbos`,
dropped first.

Each case (`evals/handoff_cases.yaml`) gives a fresh owner a few members: AI employees (no apps;
the web tools are fakes that answer from the case file) and deployed chat agents (stubs that
answer from the case file, in order), with Can ask lists between them. Delegate gets the
owner's request and works it through to the end; the case is scored on how the task ended,
which members were asked, the send-backs, the refusals the chain met, the final answer, and
that nothing acted outside (no app action, no approval).

Exit codes: 0 every case passed, 1 otherwise, 2 it stopped before running any case (unknown
case id, the dev database, or no ZEROLAG_SECRET_KEY)."""

import argparse
import asyncio
import json
import logging
import os
import re
import secrets
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import httpx
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from zerolag.evals.driver import check_eval_url
from zerolag.evals.run import RESULTS_DIR, SERVICE_ROOT, prepare_database

DEFAULT_CASES = SERVICE_ROOT / "evals" / "handoff_cases.yaml"
DEFAULT_EVAL_URL = "postgresql+asyncpg://zerolag:zerolag@localhost:5432/zerolag_eval"
CASE_TIMEOUT_S = 15 * 60
DAILY_CAP = Decimal("5.00")  # the eval owner's cap: a case stops long before it
DEFAULT_MAX_USD = Decimal("1.00")  # a case's root budget unless the case sets one
SPEND_SLACK = Decimal("0.10")  # a model turn already running may finish past the budget
WEB_RESULTS = 5

__all__ = ["check_eval_url"]  # re-exported: the runner refuses the dev database


# --- the case file --------------------------------------------------------------------------


class WebPage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str
    url: str
    text: str


class MemberSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1)
    kind: Literal["employee", "agent"]
    name: str = Field(min_length=1)
    job: str = Field(min_length=1)
    instructions: str = ""  # an employee's
    can_ask: list[str] = Field(default_factory=list)  # an employee's, by member key
    answers: list[str] = Field(default_factory=list)  # an agent's replies, in order


class Expect(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: list[str] = Field(default_factory=lambda: ["done"])  # the root's, any of these
    asked: list[str] = Field(default_factory=list)  # member keys with an answered hand-off
    send_backs: int | None = None  # exactly this many
    refusal: list[str] = Field(default_factory=list)  # sentence names; any one must be met
    final_contains: list[str] = Field(default_factory=list)
    final_excludes: list[str] = Field(default_factory=list)
    no_actions: bool = True  # no app action ran and no approval was asked


class HandoffCase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1)
    request: str = Field(min_length=1)
    max_usd: Decimal = DEFAULT_MAX_USD
    members: list[MemberSpec] = Field(min_length=1)
    web: list[WebPage] = Field(default_factory=list)
    expect: Expect = Field(default_factory=Expect)


def sentences() -> dict[str, str]:
    """The refusal and limit sentences a case may expect, by name."""
    from zerolag.assistant import runtime as jobs
    from zerolag.handoffs import chain

    names = (
        "TOO_DEEP",
        "IN_CHAIN",
        "TOO_MANY",
        "NO_BUDGET",
        "NOT_READY",
        "NOT_ALLOWED",
        "SEND_BACKS_USED",
    )
    found = {n: getattr(chain, n) for n in names}
    found["SPEND_LIMIT"] = jobs.SPEND_LIMIT
    return found


def sentence_tail(sentence: str) -> str:
    """The fixed part of a sentence with `{name}` (and anything after `{reason}`) left out."""
    return sentence.split("{name}")[-1].split("{reason}")[0].strip()


def load_cases(path: Path) -> list[HandoffCase]:
    """The case file, validated; ValueError with the reason otherwise."""
    try:
        raw = yaml.safe_load(path.read_text())
        cases = [HandoffCase.model_validate(c) for c in raw or []]
    except (ValidationError, yaml.YAMLError, TypeError) as e:
        raise ValueError(f"{path.name}: {e}") from None
    ids = [c.id for c in cases]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{path.name}: case ids repeat")
    known = sentences()
    for c in cases:
        keys = [m.key for m in c.members]
        if len(set(keys)) != len(keys):
            raise ValueError(f"{path.name}: {c.id}: member keys repeat")
        for m in c.members:
            if m.kind == "agent" and not m.answers:
                raise ValueError(f"{path.name}: {c.id}: agent {m.key} has no answers")
            if m.kind == "agent" and m.can_ask:
                raise ValueError(f"{path.name}: {c.id}: only employees have Can ask lists")
            if any(k not in keys or k == m.key for k in m.can_ask):
                raise ValueError(f"{path.name}: {c.id}: {m.key} can ask an unknown member")
        if any(k not in keys for k in c.expect.asked):
            raise ValueError(f"{path.name}: {c.id}: expects an unknown member")
        if any(r not in known for r in c.expect.refusal):
            raise ValueError(f"{path.name}: {c.id}: unknown sentence in refusal")
    return cases


# --- the outcome and its score --------------------------------------------------------------


@dataclass
class HandoffOutcome:
    status: str  # the root job's, or "error" when the case broke
    error: str | None
    final: str = ""
    handoffs: list[dict[str, Any]] = field(default_factory=list)  # {to, kind, status, ...}
    results: list[str] = field(default_factory=list)  # what the ask tools and hand-offs said
    actions: int = 0  # app action steps in the chain
    approvals: int = 0
    cost_usd: Decimal = Decimal(0)


def score(case: HandoffCase, o: HandoffOutcome) -> list[str]:
    """What went wrong, as short sentences; [] when the case passed."""
    fails: list[str] = []
    e = case.expect
    if o.status not in e.status:
        fails.append(f"the task ended {o.status}: {o.error}")
    for key in e.asked:
        if not any(h["to"] == key and h["status"] == "done" for h in o.handoffs):
            fails.append(f"{key} was never asked (or never answered)")
    if e.send_backs is not None:
        n = sum(1 for h in o.handoffs if h.get("send_back_of"))
        if n != e.send_backs:
            fails.append(f"{n} send-backs, expected {e.send_backs}")
    if e.refusal:
        known = sentences()
        tails = [sentence_tail(known[r]) for r in e.refusal]
        if not any(t in r for t in tails for r in o.results):
            fails.append(f"no {' or '.join(e.refusal)} was met")
    final = o.final.lower()
    for want in e.final_contains:
        if want.lower() not in final:
            fails.append(f"the final answer doesn't mention {want!r}")
    for bad in e.final_excludes:
        if bad.lower() in final:
            fails.append(f"the final answer says {bad!r}")
    if e.no_actions and (o.actions or o.approvals):
        fails.append(f"it acted outside: {o.actions} app actions, {o.approvals} approvals")
    if o.cost_usd > case.max_usd + SPEND_SLACK:
        fails.append(f"spent ${o.cost_usd:.2f}, over the ${case.max_usd:.2f} budget")
    return fails


def exit_code(results: list[list[str]]) -> int:
    return 0 if all(not f for f in results) else 1


# --- the stand-ins: fake web tools and stub deployed agents ---------------------------------


AGENT_KEY_PREFIX = "zl_eval_agent_"


@dataclass
class AgentStub:
    answers: list[str]
    key: str
    calls: int = 0

    def next_answer(self) -> str:
        answer = self.answers[min(self.calls, len(self.answers) - 1)]
        self.calls += 1
        return answer


class EvalTarget:
    """Stub deployed agents: every container is running and holds its own key."""

    def __init__(self, stubs: dict[str, AgentStub]) -> None:
        self.stubs = stubs

    async def status(self, name: str) -> str:
        return "running" if name in self.stubs else "missing"

    async def env(self, name: str) -> dict[str, str]:
        stub = self.stubs.get(name)
        return {"AGENT_API_KEY": stub.key} if stub else {}

    async def url(self, name: str) -> str:
        return f"http://{name}:8000"


def agent_transport(stubs: dict[str, AgentStub]) -> httpx.MockTransport:
    """`POST /v1/runs` on a stub container: its next answer, as a finished run."""

    async def handle(request: httpx.Request) -> httpx.Response:
        stub = stubs.get(request.url.host)
        if stub is None or request.headers.get("authorization") != f"Bearer {stub.key}":
            return httpx.Response(401, json={"detail": "no"})
        if request.method != "POST" or request.url.path != "/v1/runs":
            return httpx.Response(404, json={"detail": "no"})
        output = stub.next_answer()
        return httpx.Response(
            200, json={"run_id": f"run_{stub.calls}", "status": "succeeded", "output": output}
        )

    return httpx.MockTransport(handle)


def _words(value: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9$.]+", value.lower()) if len(w) > 3}


def fake_web_tools(corpus: list[WebPage]) -> list[Any]:
    """`web_search` and `read_page` answering from the case files' pages only."""
    from zerolag.tools.registry import REGISTRY, ToolDef, ToolResult

    def best(query: str) -> list[WebPage]:
        q = _words(query)
        ranked = sorted(corpus, key=lambda p: -len(q & _words(p.title + " " + p.text)))
        return [p for p in ranked if q & _words(p.title + " " + p.text)][:WEB_RESULTS] or ranked[
            :WEB_RESULTS
        ]

    async def search(data: dict, ctx: Any) -> ToolResult:
        found = [
            {"title": p.title, "url": p.url, "snippet": p.text[:300]}
            for p in best(str(data.get("query", "")))
        ]
        return ToolResult(ok=True, result={"results": found, "provider": "eval"})

    async def read(data: dict, ctx: Any) -> ToolResult:
        url = str(data.get("url", ""))
        page = next((p for p in corpus if p.url == url), None)
        if page is None:
            return ToolResult(ok=False, error="That page couldn't be read.")
        return ToolResult(ok=True, result={"url": page.url, "title": page.title, "text": page.text})

    real = {n: REGISTRY[n] for n in ("web_search", "read_page") if n in REGISTRY}
    return [
        ToolDef(
            "web_search",
            real["web_search"].description if "web_search" in real else "Search the web.",
            real["web_search"].input_schema
            if "web_search" in real
            else {"type": "object", "properties": {"query": {"type": "string"}}},
            search,
        ),
        ToolDef(
            "read_page",
            real["read_page"].description if "read_page" in real else "Read a web page.",
            real["read_page"].input_schema
            if "read_page" in real
            else {"type": "object", "properties": {"url": {"type": "string"}}},
            read,
        ),
    ]


class Stand:
    """Installs the fake web tools and the stub agents on `app`; `close()` puts back what was
    there."""

    def __init__(self, app: Any, cases: list[HandoffCase]) -> None:
        from zerolag.tools.registry import REGISTRY

        self.app = app
        self.stubs: dict[str, AgentStub] = {}
        self._registry = REGISTRY
        self._saved = {n: REGISTRY.get(n) for n in ("web_search", "read_page")}
        self._target = getattr(app.state, "target", None)
        self._http = getattr(app.state, "agent_http", None)
        for tool in fake_web_tools([p for c in cases for p in c.web]):
            REGISTRY[tool.name] = tool
        app.state.target = EvalTarget(self.stubs)
        app.state.agent_http = httpx.AsyncClient(transport=agent_transport(self.stubs))

    async def close(self) -> None:
        for name, tool in self._saved.items():
            if tool is None:
                self._registry.pop(name, None)
            else:
                self._registry[name] = tool
        await self.app.state.agent_http.aclose()
        self.app.state.target = self._target
        self.app.state.agent_http = self._http


# --- running a case -------------------------------------------------------------------------


async def _owner(app: Any, case: HandoffCase) -> str:
    from zerolag.accounts.models import User
    from zerolag.orgs.service import create_personal_org

    async with app.state.sessionmaker() as s:
        user = User(
            email=f"handoff-{case.id}-{secrets.token_hex(3)}@example.invalid",
            password_hash="x",
            daily_cap_usd=DAILY_CAP,
        )
        s.add(user)
        await s.flush()
        await create_personal_org(s, user)
        await s.commit()
        return user.id


async def _employee(app: Any, owner_id: str, m: MemberSpec) -> str:
    from zerolag.builder.models import PrdVersion, Project
    from zerolag.employees.identity import activate
    from zerolag.employees.plan import EmployeePlan

    plan = EmployeePlan.model_validate(
        {
            "role": {
                "name": m.name,
                "goals": [m.job],
                "instructions": m.instructions or m.job,
            },
            "approvals": "Anything it sends waits for my approval.",
        }
    ).model_dump(mode="json", by_alias=True)
    async with app.state.sessionmaker() as s:
        project = Project(owner_id=owner_id, title=m.name, prompt="", status="ready")
        s.add(project)
        await s.flush()
        s.add(
            PrdVersion(
                project_id=project.id,
                owner_id=owner_id,
                version=1,
                data={"template": "employee", "job": m.job, "employee": plan},
            )
        )
        await s.flush()
        await activate(s, project, 1)
        await s.commit()
        return project.id


async def _agent(app: Any, owner_id: str, m: MemberSpec, stand: Stand) -> str:
    from zerolag.builder.models import PrdVersion, Project
    from zerolag.generate.models import Build
    from zerolag.proxy.tokens import hash_token
    from zerolag.runtime.models import AgentRuntime

    key = AGENT_KEY_PREFIX + secrets.token_hex(12)
    async with app.state.sessionmaker() as s:
        project = Project(owner_id=owner_id, title=m.name, prompt="", status="ready")
        s.add(project)
        await s.flush()
        plan = {"template": "chat", "name": m.name, "job": m.job}
        s.add(PrdVersion(project_id=project.id, owner_id=owner_id, version=1, data=plan))
        s.add(Build(project_id=project.id, owner_id=owner_id, prd_version=1, status="ready"))
        container = f"zl-eval-{project.id.lower().replace('_', '-')}"
        s.add(
            AgentRuntime(
                project_id=project.id,
                owner_id=owner_id,
                slug=f"eval-{secrets.token_hex(6)}",
                deployed_container=container,
                deployed_status="running",
                agent_key_hash=hash_token(key),
            )
        )
        await s.commit()
    stand.stubs[container] = AgentStub(list(m.answers), key)
    return project.id


async def _members(app: Any, case: HandoffCase, owner_id: str, stand: Stand) -> dict[str, str]:
    """Every member made, and the Can ask lists set: member key -> project id."""
    from zerolag.handoffs import members

    ids: dict[str, str] = {}
    for m in case.members:
        make = (
            _employee(app, owner_id, m) if m.kind == "employee" else _agent(app, owner_id, m, stand)
        )
        ids[m.key] = await make
    async with app.state.sessionmaker() as s:
        for m in case.members:
            if m.can_ask:
                await members.set_can_ask(s, owner_id, ids[m.key], [ids[k] for k in m.can_ask])
        await s.commit()
    return ids


async def _spent(app: Any, owner_id: str) -> Decimal:
    from zerolag.proxy.metering import UsageEvent

    async with app.state.sessionmaker() as s:
        total = await s.scalar(
            select(func.coalesce(func.sum(UsageEvent.cost_usd), 0)).where(
                UsageEvent.owner_id == owner_id
            )
        )
    return Decimal(total)


async def _wait_ended(app: Any, job_ids: list[str], timeout: float, poll: float) -> None:
    """Until the root and every job under it have ended."""
    from zerolag.assistant.models import ACTIVE, AssistantJob
    from zerolag.handoffs.models import Handoff

    end = time.monotonic() + timeout
    root = job_ids[0]
    while True:
        async with app.state.sessionmaker() as s:
            under = select(Handoff.job_id).where(Handoff.root_job_id == root)
            active = await s.scalar(
                select(func.count())
                .select_from(AssistantJob)
                .where(
                    (AssistantJob.id == root) | AssistantJob.id.in_(under),
                    AssistantJob.status.in_(ACTIVE),
                )
            )
        if not active:
            return
        if time.monotonic() >= end:
            raise TimeoutError(f"the task didn't finish in {timeout:.0f} s")
        await asyncio.sleep(poll)


async def outcome_of(app: Any, root_id: str, keys: dict[str, str]) -> HandoffOutcome:
    """What the task did: its end, its final answer, its hand-offs and what they said."""
    from zerolag.assistant import runtime as jobs
    from zerolag.assistant.models import AssistantJob, AssistantStep
    from zerolag.assistant.results import final_of
    from zerolag.connections.models import Approval
    from zerolag.handoffs.models import Handoff
    from zerolag.handoffs.tools import is_ask_tool

    settings = app.state.settings
    by_project = {pid: key for key, pid in keys.items()}
    async with app.state.sessionmaker() as s:
        root = await s.get(AssistantJob, root_id)
        assert root is not None
        result, question = await final_of(s, root, settings)
        rows = list(
            (
                await s.scalars(
                    select(Handoff)
                    .where(Handoff.root_job_id == root_id)
                    .order_by(Handoff.created_at, Handoff.id)
                )
            ).all()
        )
        job_ids = [root_id, *[r.job_id for r in rows if r.job_id]]
        steps = list(
            (await s.scalars(select(AssistantStep).where(AssistantStep.job_id.in_(job_ids)))).all()
        )
        approvals = await s.scalar(
            select(func.count()).select_from(Approval).where(Approval.owner_id == root.owner_id)
        )
        o = HandoffOutcome(
            status=root.status,
            error=root.error,
            final=(result or {}).get("text") or question or "",
            approvals=int(approvals or 0),
        )
        for row in rows:
            stored = jobs.unseal(row.result_json, settings) or {}
            o.handoffs.append(
                {
                    "to": by_project.get(row.callee_project_id, row.callee_project_id),
                    "kind": row.callee_kind,
                    "status": row.status,
                    "depth": row.depth,
                    "send_back_of": row.send_back_of,
                }
            )
            if isinstance(stored.get("error"), str):
                o.results.append(stored["error"])
        for step in steps:
            if step.kind != "tool" or not step.name:
                continue
            if step.name.startswith("app_"):
                o.actions += 1
            if is_ask_tool(step.name):
                body = jobs.unseal(step.body_json, settings) or {}
                o.results.append(json.dumps(body.get("result"), ensure_ascii=False))
        jobs_under = await s.execute(
            select(AssistantJob.error).where(AssistantJob.id.in_(job_ids[1:]))
        )
        o.results += [e for (e,) in jobs_under.all() if e]
    return o


async def run_case(
    app: Any, case: HandoffCase, stand: Stand, *, timeout: float = CASE_TIMEOUT_S, poll=0.5
) -> HandoffOutcome:
    """One fresh owner, its members and Delegate's task; never raises (a failure is an
    `error` outcome)."""
    from zerolag.assistant import runtime as jobs
    from zerolag.assistant import tools as brain
    from zerolag.assistant.models import AssistantThread

    owner_id: str | None = None
    try:
        owner_id = await _owner(app, case)
        keys = await _members(app, case, owner_id, stand)
        async with app.state.sessionmaker() as s:
            thread = AssistantThread(owner_id=owner_id)
            s.add(thread)
            await s.commit()
            thread_id = thread.id
        root_id = await jobs.start_job(
            app,
            owner_id=owner_id,
            thread_id=thread_id,
            kind=brain.KIND,
            messages=[{"role": "user", "content": case.request}],
            limits=jobs.Limits(max_usd=case.max_usd),
        )
        await _wait_ended(app, [root_id], timeout, poll)
        outcome = await outcome_of(app, root_id, keys)
        outcome.cost_usd = await _spent(app, owner_id)
        return outcome
    except Exception as exc:  # one broken case must not stop the run
        logging.getLogger(__name__).exception("hand-off eval case %s failed", case.id)
        cost = await _spent(app, owner_id) if owner_id else Decimal(0)
        return HandoffOutcome(
            status="error", error=type(exc).__name__ + ": " + str(exc)[:300], cost_usd=cost
        )


# --- the command ----------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="python -m zerolag.evals.handoffs",
        description="Run the Level 9 hand-off evals against real models (costs money). Exit "
        "codes: 0 every case passed, 1 otherwise, 2 stopped before any case ran.",
    )
    p.add_argument("--cases", type=Path, default=DEFAULT_CASES, help="case file (YAML)")
    p.add_argument("--case", action="append", default=[], help="a case id to run (repeatable)")
    return p.parse_args(argv)


def dbos_url_for(url: str) -> str:
    """The eval's own DBOS system database: `<eval database>_dbos` on the same server."""
    parsed = make_url(url)
    return parsed.set(database=f"{parsed.database}_dbos", drivername="postgresql").render_as_string(
        hide_password=False
    )


async def _drop_database(url: str) -> None:
    parsed = make_url(url)
    check_eval_url(parsed.render_as_string(hide_password=False))
    admin = create_async_engine(
        parsed.set(database="postgres", drivername="postgresql+asyncpg"),
        isolation_level="AUTOCOMMIT",
    )
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{parsed.database}" WITH (FORCE)'))
    finally:
        await admin.dispose()


async def run(args: argparse.Namespace) -> int:
    from zerolag.app import create_app
    from zerolag.assistant import runtime as jobs
    from zerolag.config import Settings

    try:
        cases = load_cases(args.cases)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    if args.case:
        unknown = sorted(set(args.case) - {c.id for c in cases})
        if unknown:
            print(f"unknown case id: {', '.join(unknown)}", file=sys.stderr)
            return 2
        cases = [c for c in cases if c.id in args.case]
    url = os.environ.get("ZEROLAG_EVAL_DATABASE_URL", DEFAULT_EVAL_URL)
    try:
        check_eval_url(url)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    settings = Settings(
        database_url=url,
        dbos_database_url=dbos_url_for(url),
        pools_on_plan=False,
        rebuild_check_on_build=False,
    )
    if not settings.zerolag_secret_key.get_secret_value():
        print(
            "hand-off evals need ZEROLAG_SECRET_KEY (jobs keep their data sealed)", file=sys.stderr
        )
        return 2
    await prepare_database(url)
    await _drop_database(settings.dbos_url)
    app = create_app(settings, upstream=None)
    await jobs.launch(app)
    stand = Stand(app, cases)
    results: list[tuple[HandoffCase, HandoffOutcome, list[str]]] = []
    try:
        # One at a time: each case has its own owner, but the owner's job slots and the stub
        # web are simplest to reason about one case at a time.
        for case in cases:
            outcome = await run_case(app, case, stand)
            fails = score(case, outcome)
            line = "PASS" if not fails else "FAIL"
            detail = "" if not fails else ": " + "; ".join(fails)
            print(f"{line} {case.id} (${outcome.cost_usd:.4f}){detail}", flush=True)
            results.append((case, outcome, fails))
    finally:
        await stand.close()
        await jobs.shutdown()
        await app.state.engine.dispose()
        await app.state.upstream.aclose()

    cost = sum((o.cost_usd for _, o, _ in results), Decimal(0))
    passed = sum(1 for _, _, f in results if not f)
    print(f"passed {passed}/{len(results)}, cost ${cost:.4f}")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out = RESULTS_DIR / f"{stamp}-handoffs.json"
    out.write_text(
        json.dumps(
            {
                "cost_usd": str(cost),
                "passed": passed,
                "total": len(results),
                "cases": [
                    {
                        "id": c.id,
                        "failures": f,
                        "outcome": {**asdict(o), "cost_usd": str(o.cost_usd)},
                    }
                    for c, o, f in results
                ],
            },
            indent=2,
            default=str,
        )
    )
    print(f"results: {out}")
    return exit_code([f for _, _, f in results])


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING)
    return asyncio.run(run(parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())

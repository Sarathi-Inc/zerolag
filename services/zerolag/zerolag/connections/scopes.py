"""What an "always allow" rule covers, and what a card may offer.

A rule (`standing_permissions` row) has a scope:

- `any`: every call of the action (the old meaning; still used for plain writes);
- `sql`: one statement kind on one table in one project (`{"project", "statement", "table"}`);
- `recipients`: one recipient (`{"exact": addr}` or `{"channel": id}`) or one company email
  domain (`{"domain": d}`).

Everything here is pure: the gate and the routes give it the call's app, action, risk and
arguments (the stored item's, never a browser's). Facts per action come from
`config/app_risk.yaml` (`sql_actions`, `recipients`, `resolve_recipients`, `unscoped_sends`,
`prefer`, `free_mail_domains`).
"""

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from zerolag.connections.risk import load_config, sql_call

ScopeKind = Literal["any", "sql", "recipients"]
RecipientKind = Literal["email", "channel"]

STANDING_RISKS = ("write", "send")

UNSCOPED = "This can't be always allowed, because Zerolag can't tell who it reaches."
FOLLOWS_EMAIL_RULES = (
    "This follows the agent's email rules: it runs on its own when every recipient is allowed."
)


@dataclass(frozen=True)
class Scope:
    kind: ScopeKind
    data: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Option:
    choice: str  # "default", "exact" or "domain"
    sentence: str
    scopes: list[Scope]


# --- config ---------------------------------------------------------------------------------


def _section(name: str) -> Any:
    return load_config().get(name) or {}


def recipient_spec(action: str) -> dict | None:
    spec = _section("recipients").get(action)
    return spec if isinstance(spec, dict) else None


def resolver_for(action: str) -> dict | None:
    spec = _section("resolve_recipients").get(action)
    return spec if isinstance(spec, dict) else None


def prefer_for(action: str) -> str | None:
    p = _section("prefer").get(action)
    return p if isinstance(p, str) else None


def is_unscoped_send(action: str, risk: str) -> bool:
    """A send whose recipients can't be found: listed, or simply not mapped."""
    if action in (_section("unscoped_sends") or []):
        return True
    return risk == "send" and recipient_spec(action) is None and resolver_for(action) is None


def _free_mail() -> frozenset[str]:
    return frozenset(str(d).lower() for d in (_section("free_mail_domains") or []))


# --- recipients -----------------------------------------------------------------------------

_ANGLE = re.compile(r"<([^<>]*)>")


# Stands for a recipient in a shape Zerolag doesn't read: it never matches a rule, so the
# call asks (failing open would skip a recipient the app may still deliver to).
UNREADABLE = "\x00unreadable"


def _pieces(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return re.split(r"[,;]", value)
    if isinstance(value, list):
        out: list[str] = []
        for v in value:
            out.extend(_pieces(v))
        return out
    if isinstance(value, dict):  # e.g. {"email": "a@b.c"} in attendee lists
        e = value.get("email") or value.get("address")
        return _pieces(e) if isinstance(e, str) else [UNREADABLE]
    return [UNREADABLE]


def normalise(kind: RecipientKind, raw: str) -> str:
    s = raw.strip()
    if kind == "email":
        m = _ANGLE.search(s)
        return (m.group(1) if m else s).strip().lower()
    c = s.lstrip("#").strip().lower()
    return c if re.fullmatch(r"[a-z0-9._-]+", c) else (UNREADABLE if c else "")


def recipient_list(kind: RecipientKind, values: list[Any]) -> list[str]:
    seen: list[str] = []
    for v in values:
        for p in _pieces(v):
            n = normalise(kind, p)
            if n and n not in seen:
                seen.append(n)
    return seen


def recipients(app: str, action: str, args: dict) -> tuple[RecipientKind, list[str]] | None:
    """Who a mapped send reaches, from its own arguments; None when not mapped or nobody."""
    spec = recipient_spec(action)
    if spec is None or not isinstance(args, dict):
        return None
    kind: RecipientKind = "channel" if spec.get("kind") == "channel" else "email"
    found = recipient_list(kind, [args.get(a) for a in spec.get("args") or []])
    return (kind, found) if found else None


# One plain address: no spaces, control characters, quotes, brackets or separators that could
# make an app read it as several.
_EMAIL = re.compile(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9-]+(\.[a-z0-9-]+)+")


def _valid_email(addr: str) -> bool:
    return _EMAIL.fullmatch(addr) is not None


def domain_of(addr: str) -> str:
    return addr.rpartition("@")[2]


# --- options for a card -----------------------------------------------------------------------


def _table_name(table: str) -> str:
    return table.removeprefix("public.")


def _sql_phrase(statement: str, table: str) -> str:
    t = _table_name(table)
    return f"inserts into {t}" if statement == "insert" else f"updates to rows in {t}"


def _who_phrase(spec: dict, scopes: list[Scope]) -> str:
    noun, to = spec.get("noun", "messages"), spec.get("to", "to")
    vals = [s.data.get("exact") or s.data.get("channel") for s in scopes]
    doms = [s.data["domain"] for s in scopes if "domain" in s.data]
    if doms:
        return f"{noun} {to} anyone at {doms[0]}"
    return f"{noun} {to} {', '.join(v for v in vals if v)}"


def _spec_for_rules(action: str) -> dict | None:
    """The recipients spec a send's rules use (a draft send uses its email action's)."""
    r = resolver_for(action)
    if r is not None:
        return recipient_spec(r.get("rules_of", ""))
    return recipient_spec(action)


def options(app: str, action: str, risk: str, args: dict) -> list[Option]:
    """What "always allow" may offer for this call; empty when it can't be always allowed."""
    if risk not in STANDING_RISKS:
        return []
    call = sql_call(app, action, args)
    if call is not None:
        ref = args.get("ref") if isinstance(args, dict) else None
        if call.kind not in ("insert", "update", "upsert") or not isinstance(ref, str) or not ref:
            return []
        kinds = ["insert", "update"] if call.kind == "upsert" else [call.kind]
        scopes = [
            Scope("sql", {"project": ref, "statement": k, "table": call.table}) for k in kinds
        ]
        t = _table_name(call.table or "")
        phrase = (
            f"inserts and updates to rows in {t}"
            if call.kind == "upsert"
            else _sql_phrase(call.kind, call.table or "")
        )
        return [Option("default", f"Always allow {phrase}", scopes)]
    if resolver_for(action) is not None or is_unscoped_send(action, risk):
        return []
    spec = recipient_spec(action)
    if spec is None:
        return [Option("default", f"Always allow {action_phrase(app, action)}", [Scope("any")])]
    found = recipients(app, action, args)
    if found is None:
        return []
    kind, who = found
    if kind == "email" and not all(_valid_email(a) for a in who):
        return []
    key = "channel" if kind == "channel" else "exact"
    exact = [Scope("recipients", {key: w}) for w in who]
    out = [Option("exact", f"Always allow {_who_phrase(spec, exact)}", exact)]
    if kind == "email":
        doms = {domain_of(a) for a in who}
        if len(doms) == 1 and (d := doms.pop()) not in _free_mail():
            dom = [Scope("recipients", {"domain": d})]
            out.append(Option("domain", f"Always allow {_who_phrase(spec, dom)}", dom))
    return out


def blocked_reason(app: str, action: str, risk: str, args: dict) -> str | None:
    """The sentence a card shows instead of "always allow", when there is one."""
    call = sql_call(app, action, args)
    if call is not None:
        return call.why or None
    if risk not in STANDING_RISKS:
        return None
    if resolver_for(action) is not None:
        return FOLLOWS_EMAIL_RULES
    if is_unscoped_send(action, risk):
        return UNSCOPED
    if recipient_spec(action) is not None and not options(app, action, risk, args):
        return UNSCOPED
    return None


# --- matching -------------------------------------------------------------------------------


def _recipient_ok(kind: RecipientKind, who: str, scopes: list[Scope]) -> bool:
    for s in scopes:
        if s.kind != "recipients":
            continue
        if kind == "channel" and s.data.get("channel") == who:
            return True
        if (
            kind == "email"
            and _valid_email(who)
            and (s.data.get("exact") == who or s.data.get("domain") == domain_of(who))
        ):
            return True
    return False


def covered(
    scopes: list[Scope], app: str, action: str, args: dict, found: list[str] | None = None
) -> bool:
    """Whether these rules (of one agent, for this action) let this call run without asking.

    `found`: recipients a lookup found (a draft send); otherwise they come from the args."""
    if any(s.kind == "any" for s in scopes):
        return True
    call = sql_call(app, action, args)
    if call is not None:
        if call.kind not in ("insert", "update", "upsert"):
            return False
        ref = args.get("ref") if isinstance(args, dict) else None
        need = ["insert", "update"] if call.kind == "upsert" else [call.kind]
        return all(
            any(
                s.kind == "sql"
                and s.data.get("project") == ref
                and s.data.get("statement") == k
                and s.data.get("table") == call.table
                for s in scopes
            )
            for k in need
        )
    spec = _spec_for_rules(action)
    if spec is None:
        return False
    kind: RecipientKind = "channel" if spec.get("kind") == "channel" else "email"
    if found is not None:
        who = recipient_list(kind, list(found))
    else:
        got = recipients(app, action, args)
        who = got[1] if got else []
    return bool(who) and all(_recipient_ok(kind, w, scopes) for w in who)


def matches(
    scope: Scope, app: str, action: str, args: dict, found: list[str] | None = None
) -> bool:
    return covered([scope], app, action, args, found)


# --- sentences ------------------------------------------------------------------------------


def action_phrase(app: str, action: str) -> str:
    """`GMAIL_SEND_EMAIL` → `gmail: send email`."""
    prefix = app.upper() + "_"
    rest = action[len(prefix) :] if action.upper().startswith(prefix) else action
    return f"{app.lower()}: {rest.replace('_', ' ').lower()}"


def is_broad(action: str, kind: ScopeKind) -> bool:
    """An old `any` rule on a send that now gets narrow rules (or none)."""
    return kind == "any" and (
        recipient_spec(action) is not None
        or resolver_for(action) is not None
        or action in (_section("unscoped_sends") or [])
    )


def rule_sentence(app: str, action: str, scope: Scope, risk: str | None = None) -> str:
    """One rule as the Always allowed list shows it (capitalised, no "Always allow")."""
    if scope.kind == "sql":
        s = _sql_phrase(scope.data.get("statement", ""), scope.data.get("table", ""))
    elif scope.kind == "recipients":
        spec = _spec_for_rules(action) or {}
        s = _who_phrase(spec, [scope])
    else:
        s = action_phrase(app, action)
        if is_broad(action, "any") or risk == "send":
            s += " to anyone"
    return s[:1].upper() + s[1:]

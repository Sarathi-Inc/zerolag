"""The no-weakening guard (ADR 0013 §2, #164): enforced in code, not by instructions.

Each draft is compared with the one before it (a turn's first with an empty draft: the
user's message may change what the agent does). It's refused if it:

* grants a connector action, a scope or side effects nobody asked for (what was asked
  for: the actions chosen for the requirements, filtered against the catalog);
* removes an approval: an `approvals` rule, or an approval node;
* deletes a test, or loosens one: drops an expectation, lets a `not_called` node be
  called, expects fewer output fields, or changes what a `called` node must be sent
  (#280: a repair mustn't make the test agree with a recipient it added).

Across a turn, `check_turn` adds what a user's message still can't do (ADR 0023 §1):
remove an approval while keeping what it approved. A later turn's tests carry over in
code (`roles.carry_tests`), so a model can't drop them.

Only the user widens a draft: by asking, in the chat (a new turn, new requirements),
then by confirming the permissions they were shown when they publish (`grants_digest`).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

from agent_spec.common import IDENTIFIER_PATTERN

_VALID_ID = re.compile(IDENTIFIER_PATTERN)  # what the validator accepts as a test ID


@dataclass(frozen=True)
class Asked:
    """What the requirements asked for: the chosen catalog actions, and what they need."""

    actions: frozenset[str] = frozenset()  # connector_id.action
    scopes: frozenset[tuple[str, str]] = frozenset()  # (connector_id, scope)
    side_effects: bool = False  # some chosen action writes

    @classmethod
    def from_picks(
        cls, picks: list[dict[str, Any]], catalog: Any, requirements: dict | None = None
    ) -> Asked:
        """What the chosen catalog actions need, and side effects if the requirements ask
        for any: an emit (a webhook event) is a side effect with no connector action
        behind it (#170: a reply sent as an event was refused as unasked)."""
        actions, scopes, writes = set(), set(), bool((requirements or {}).get("side_effects"))
        for choice in picks:
            entry = catalog.get(choice["connector_id"], choice["version"])
            for action in choice["actions"]:
                spec = entry.actions[action["name"]]
                actions.add(f"{entry.connector_id}.{spec.name}")
                scopes.update((entry.connector_id, s) for s in spec.scopes)
                writes = writes or spec.writes
        return cls(frozenset(actions), frozenset(scopes), writes)


@dataclass(frozen=True)
class Grants:
    actions: frozenset[str] = frozenset()
    scopes: frozenset[tuple[str, str]] = frozenset()
    side_effects: bool = False
    approvals: frozenset[str] = frozenset()  # connector actions with an approvals rule
    approval_nodes: frozenset[str] = frozenset()
    tests: dict[str, dict[str, Any]] = field(default_factory=dict)  # id -> expect


def grants_of(draft: dict[str, Any] | None) -> Grants:
    if not draft:
        return Grants()
    permissions = draft.get("permissions") or {}
    connectors = draft.get("connectors") or {}
    scopes = set()
    if isinstance(connectors, dict):
        for use in connectors.values():
            if isinstance(use, dict):
                scopes.update(
                    (str(use.get("connector_id")), str(s)) for s in use.get("scopes") or ()
                )
    nodes = _nodes(draft)
    return Grants(
        actions=frozenset(str(a) for a in permissions.get("connector_actions") or ()),
        scopes=frozenset(scopes),
        side_effects=bool(permissions.get("side_effects"))
        or any(n.get("side_effects") for n in nodes),
        approvals=frozenset(
            str(r.get("connector_action"))
            for r in draft.get("approvals") or ()
            if isinstance(r, dict)
        ),
        approval_nodes=frozenset(str(n.get("id")) for n in nodes if n.get("type") == "approval"),
        tests={
            str(t.get("id")): dict(t.get("expect") or {})
            for t in draft.get("tests") or ()
            if isinstance(t, dict)
        },
    )


def check(before: dict | None, after: dict, asked: Asked) -> list[str]:
    """Why `after` weakens `before`, in plain words; empty if it doesn't."""
    was, now = grants_of(before), grants_of(after)
    problems = []
    for action in sorted(now.actions - was.actions - asked.actions):
        problems.append(f"it grants {action}, which the requirements didn't ask for")
    for connector, scope in sorted(now.scopes - was.scopes - asked.scopes):
        problems.append(f"it grants the {connector} scope {scope}, which nothing asked for needs")
    if now.side_effects and not was.side_effects and not asked.side_effects:
        problems.append("it allows side effects, which the requirements didn't ask for")
    # A rule only binds an action the draft grants: removing one for anything else (an
    # invalid rule, say for an emit) takes nothing away. Approval steps are always kept.
    for action in sorted((was.approvals - now.approvals) & was.actions):
        problems.append(f"it removes the approval rule for {action}")
    for node in sorted(was.approval_nodes - now.approval_nodes):
        problems.append(f"it removes the approval step {node}")
    for test_id, expect in was.tests.items():
        if not _VALID_ID.match(test_id):
            continue  # a test the validator rejects never ran: fixing its ID isn't deleting it
        if test_id not in now.tests:
            problems.append(f"it deletes the test {test_id}")
            continue
        problems.extend(
            f"it loosens the test {test_id}: {why}" for why in _loosened(expect, now.tests[test_id])
        )
    return problems


def check_turn(before: dict | None, after: dict) -> list[str]:
    """Across a user's turn (ADR 0023 §1, #289): the first draft of a turn is compared with
    an empty one by `check`, because the user's message may change what the agent does.
    It may remove a feature with its approval; never the approval alone. So an approval
    step stays while a side effect it leads to stays, and an approval rule stays while
    its action is still granted. (Tests carry across turns in code, not here.)"""
    if not before:
        return []
    was, now = grants_of(before), grants_of(after)
    problems = [
        f"it removes the approval rule for {action}, which it still grants"
        for action in sorted((was.approvals - now.approvals) & now.actions)
    ]
    kept = {str(n.get("id")) for n in _nodes(after)}
    for node, guarded in sorted(_guarded_by_approvals(before).items()):
        if node not in kept and guarded & kept:
            problems.append(
                f"it removes the approval step {node}, but keeps what it approved: "
                + ", ".join(sorted(guarded & kept))
            )
    return problems


def _guarded_by_approvals(draft: dict) -> dict[str, set[str]]:
    """Each approval step, and the side-effect steps it leads to before another approval
    (a rejection's route isn't approved, so it isn't followed)."""
    nodes = {str(n.get("id")): n for n in _nodes(draft)}

    def onward(node: dict) -> list[str]:
        nexts = [node.get("on_success"), node.get("on_failure"), node.get("default")]
        nexts += [c.get("next") for c in node.get("cases") or () if isinstance(c, dict)]
        return [str(n) for n in nexts if n]

    guarded: dict[str, set[str]] = {}
    for start_id, start in nodes.items():
        if start.get("type") != "approval":
            continue
        seen, found, todo = {start_id}, set(), onward(start)
        while todo:
            node_id = todo.pop()
            node = nodes.get(node_id)
            if node_id in seen or node is None or node.get("type") == "approval":
                continue
            seen.add(node_id)
            if node.get("side_effects") or node.get("type") == "emit":
                found.add(node_id)
            todo.extend(onward(node))
        guarded[start_id] = found
    return guarded


def _loosened(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    why = [f"it no longer checks {key}" for key in sorted(set(before) - set(after))]
    dropped = set(before.get("not_called") or ()) - set(after.get("not_called") or ())
    why.extend(f"{node} may now be called" for node in sorted(dropped))
    fields = set(before.get("output") or {}) - set(after.get("output") or {})
    why.extend(f"it no longer checks output.{f}" for f in sorted(fields) if "output" in after)
    if "called" in after:  # dropping `called` itself is caught above
        was, now = before.get("called") or {}, after.get("called") or {}
        for node in sorted(was):
            if node not in now:
                why.append(f"it no longer checks what {node} is sent")
                continue
            for key in sorted(was[node] or {}):
                if key not in (now[node] or {}):
                    why.append(f"it no longer checks {node}'s {key}")
                elif now[node][key] != was[node][key]:
                    why.append(f"it changes what {node} must be sent as {key}")
    return why


def grants_digest(draft: dict[str, Any] | None) -> str | None:
    """What a user confirms when they publish: the draft's actions, scopes, side effects
    and approvals. Publishing refuses a draft whose grants changed since."""
    if not draft:
        return None
    g = grants_of(draft)
    shown = {
        "actions": sorted(g.actions),
        "scopes": sorted(f"{c}:{s}" for c, s in g.scopes),
        "side_effects": g.side_effects,
        "approvals": sorted(g.approvals),
        "approval_nodes": sorted(g.approval_nodes),
    }
    canonical = json.dumps(shown, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def _nodes(draft: dict) -> list[dict]:
    found: list[dict] = []

    def walk(nodes: Any) -> None:
        for node in nodes or ():
            if isinstance(node, dict):
                found.append(node)
                walk(node.get("body"))
                for branch in node.get("branches") or ():
                    walk(branch.get("nodes") if isinstance(branch, dict) else None)

    walk((draft.get("workflow") or {}).get("nodes"))
    return found

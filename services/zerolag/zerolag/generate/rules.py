"""Learned rules: the section the improver edits, kept at the end of an agent's `prompt.md`.

The builder writes the base prompt; Zerolag appends the agent's current learned rules after a
marker line, so a plan rebuild keeps them and the improver changes only that section.
"""

MARKER = "<!-- zerolag:learned-rules -->"
HEADING = "## Learned rules"
MAX_RULES = 3000


def split_rules(prompt: str) -> tuple[str, str]:
    """(base, rules): split at the last marker line. No marker: (prompt.rstrip(), "")."""
    lines = prompt.splitlines(keepends=True)
    at = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].strip() == MARKER), None)
    if at is None:
        return prompt.rstrip(), ""
    base = "".join(lines[:at]).rstrip()
    rest = lines[at + 1 :]
    if rest and rest[0].strip() == HEADING:
        rest = rest[1:]
    return base, "".join(rest).strip()


def rules_block(rules: str) -> str:
    """The suffix `join_rules` adds for `rules` ("" for none)."""
    if not rules.strip():
        return ""
    return f"\n\n{MARKER}\n{HEADING}\n\n{rules.strip()}\n"


def join_rules(base: str, rules: str) -> str:
    """`base` (without any rules section it holds) followed by `rules`. With no rules and no
    marker in `base`, `base` is returned unchanged."""
    has_marker = any(line.strip() == MARKER for line in base.splitlines())
    if has_marker:
        base = split_rules(base)[0]
    if not rules.strip():
        return base
    return base.rstrip() + rules_block(rules)


# --- itemised rules (Level 8) -------------------------------------------------------------------
# The improver changes rules by numbered operations on their items, never by rewriting them all.

MAX_OPS = 3
OPS = ("add", "edit", "remove")
TOO_MANY_OPS = f"The improver proposed more than {MAX_OPS} rule changes. Try again."
BAD_OPS = "The improver's rule changes couldn't be applied. Try again."
_BULLETS = ("- ", "* ")


class BadOps(Exception):
    """str(e) is the plain sentence shown to the owner."""


def _bullet(line: str) -> str | None:
    """The text after a bullet marker, or None when `line` is not a bullet."""
    s = line.strip()
    if s in ("-", "*"):
        return ""
    return s[2:].strip() if s.startswith(_BULLETS) else None


def rule_items(rules: str) -> list[str]:
    """One item per Markdown bullet (`- ` or `* `); a non-bullet line continues the previous
    item; text before the first bullet is one item. Blank lines are dropped."""
    items: list[list[str]] = []
    for line in rules.splitlines():
        if not line.strip():
            continue
        text = _bullet(line)
        if text is not None:
            items.append([text] if text else [])
        elif items:
            items[-1].append(line.strip())
        else:
            items.append([line.strip()])
    return [t for t in ("\n".join(lines) for lines in items) if t]


def join_items(items: list[str]) -> str:
    return "\n".join(f"- {t}" for t in items)


def _text(op: dict[str, object]) -> str:
    """An add's or edit's text as exactly one item (a leading "- " is dropped). Text that would
    read back as several items is refused: one operation changes one item."""
    text = op.get("text")
    if not isinstance(text, str):
        raise BadOps(BAD_OPS)
    text = text.strip()
    if _bullet(text.splitlines()[0] if text else "") is None:
        text = "- " + text
    items = rule_items(text)
    if len(items) != 1:
        raise BadOps(BAD_OPS)
    return items[0]


def apply_ops(items: list[str], ops: object) -> list[str]:
    """`items` with up to `MAX_OPS` operations applied, all against the original numbering
    (1-based): {"op": "add", "text"}, {"op": "edit", "item", "text"}, {"op": "remove", "item"}.
    Edits stay in place, removed items drop out and added items go last. Raises `BadOps` for
    too many operations, an unknown one, a missing or out-of-range item, empty text, or two
    operations on one item; nothing is applied then."""
    if not isinstance(ops, list):
        raise BadOps(BAD_OPS)
    if len(ops) > MAX_OPS:
        raise BadOps(TOO_MANY_OPS)
    edits: dict[int, str] = {}
    removed: set[int] = set()
    added: list[str] = []
    for op in ops:
        if not isinstance(op, dict) or op.get("op") not in OPS:
            raise BadOps(BAD_OPS)
        if op["op"] == "add":
            added.append(_text(op))
            continue
        n = op.get("item")
        if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= len(items):
            raise BadOps(BAD_OPS)
        if n in edits or n in removed:
            raise BadOps(BAD_OPS)
        if op["op"] == "edit":
            edits[n] = _text(op)
        else:
            removed.add(n)
    kept = [edits.get(n, t) for n, t in enumerate(items, 1) if n not in removed]
    return kept + added

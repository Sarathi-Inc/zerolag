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

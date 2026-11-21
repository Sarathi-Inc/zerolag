"""`python -m agent_worker.builder.skills --hashes`: each skill's current hash, for review."""

import sys

from . import HERE, digest


def main() -> int:
    if sys.argv[1:] != ["--hashes"]:
        print("usage: python -m agent_worker.builder.skills --hashes")
        return 2
    for path in sorted(HERE.glob("*/SKILL.md")):
        print(f"{path.parent.name}: {digest(path.parent)}")
    return 0


raise SystemExit(main())

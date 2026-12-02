"""The agent's own copies of Zerolag's built-in tools, for standalone mode (no
`ZEROLAG_TOOLS_URL`): the same code Zerolag's tool gateway runs, kept identical by
Zerolag's drift test. Don't edit these files here; change Zerolag's and copy them over."""

# Importing search and web_safe registers their tools.
from . import knowledge_local, registry, search, web_safe  # noqa: F401

# knowledge_search: Zerolag runs its own; here it searches the package's knowledge snapshot.
registry.register(knowledge_local.TOOL)

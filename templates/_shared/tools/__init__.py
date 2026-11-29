"""The agent's own copies of Zerolag's built-in tools, for standalone mode (no
`ZEROLAG_TOOLS_URL`): the same code Zerolag's tool gateway runs, kept identical by
Zerolag's drift test. Don't edit these files here; change Zerolag's and copy them over."""

from . import search, web_safe  # noqa: F401  (importing registers the tools)

"""Skills for your AI tool: the Markdown an AI tool (Claude Code or any MCP or HTTP client)
loads to build, connect and operate Zerolag agents, served at `/skills/<name>/SKILL.md`.

Not the account's skill library (`zerolag.skills`, `/v1/skills`): those are skills your agents
load. These are written in the repo (`files/`) and filled in when served."""

from zerolag.tool_skills.routes import router

__all__ = ["router"]

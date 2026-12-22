"""The MCP surface at `/mcp` (streamable HTTP, stateless, JSON responses), ported from the
chat and io skeletons' app/mcp_server.py: a chat agent offers one tool, `send_message`; an
io agent one tool, `run`."""

import logging

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel
from starlette.routing import BaseRoute

from zerolag.agents.runs import Runner
from zerolag.agents.store import UNEXPECTED, ConversationNotFound, InvalidInput, check_input

log = logging.getLogger("zerolag.agents.mcp")


class Reply(BaseModel):
    conversation_id: str
    reply: str


def _chat_tool(server: MCPServer, runner: Runner, job: str) -> None:
    @server.tool(description=f"{job} Leave conversation_id out to start a new conversation.")
    async def send_message(message: str, conversation_id: str | None = None) -> Reply:
        """Send a message; pass the returned conversation_id to continue the conversation."""
        try:
            check_input(message)  # before starting a conversation for it
            if conversation_id is None:
                conversation_id = (await runner.new_conversation()).id
            result = await runner.run(message, conversation_id)
        except InvalidInput as e:
            raise ToolError(str(e)) from None
        except ConversationNotFound:
            raise ToolError("No conversation with that id; leave it out to start one.") from None
        except Exception:
            log.exception("An MCP call failed unexpectedly")
            raise ToolError(UNEXPECTED) from None
        if result.status != "succeeded":
            raise ToolError(result.error or "The run failed.")
        return Reply(conversation_id=conversation_id, reply=result.output or "")


def _io_tool(server: MCPServer, runner: Runner, job: str) -> None:
    @server.tool(description=job)
    async def run(input: str) -> str:
        """Send one input to the agent and get its output back."""
        try:
            result = await runner.run(input)
        except InvalidInput as e:
            raise ToolError(str(e)) from None
        except Exception:
            log.exception("An MCP call failed unexpectedly")
            raise ToolError(UNEXPECTED) from None
        if result.status != "succeeded":
            raise ToolError(result.error or "The run failed.")
        return result.output or ""


def build_mcp(runner: Runner, name: str, job: str) -> tuple[MCPServer, list[BaseRoute]]:
    """The server (its session manager must run in the app's lifespan) and its routes."""
    server = MCPServer(name=name, instructions=job)
    (_chat_tool if runner.chat else _io_tool)(server, runner, job)
    app = server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        # Every request carries the bearer key, which a DNS-rebinding page can't send.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return server, list(app.routes)

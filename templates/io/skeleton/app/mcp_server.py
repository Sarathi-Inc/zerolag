"""The MCP surface at `/mcp` (streamable HTTP): one tool, `run`."""

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from starlette.routing import BaseRoute

from .runs import Runner


def build_mcp(runner: Runner, name: str, job: str) -> tuple[MCPServer, list[BaseRoute]]:
    """The server (its session manager must run in the app's lifespan) and its routes."""
    server = MCPServer(name=name, instructions=job)

    @server.tool(description=job)
    async def run(input: str) -> str:
        """Send one input to the agent and get its output back."""
        result = await runner.run(input)
        if result.status != "succeeded":
            raise ToolError(result.error or "The run failed.")
        return result.output or ""

    app = server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        # Every request carries the bearer key, which a DNS-rebinding page can't send.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return server, list(app.routes)

"""Runs a stdio MCP server inside a run's sandbox, one process per call (ADR 0010, #115)."""

from .session import CREDENTIAL_ENV, McpServer, call_tool

__all__ = ["CREDENTIAL_ENV", "McpServer", "call_tool"]

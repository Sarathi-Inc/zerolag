/** Where a run was started from (#191), as a person would say it. */
export function channelName(channel: string | undefined): string {
  return channel === "mcp" ? "MCP" : channel === "a2a" ? "A2A" : "API or UI";
}

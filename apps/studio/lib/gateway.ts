/** Snippets name the token by this environment variable; the token itself is never in them. */
export const TOKEN_VAR = "ZEROLAG_TOKEN";

/** Example calls to the model gateway at `url` (from the server: its public address). */
export function gatewaySnippets(url: string): { python: string; curl: string } {
  return {
    python: [
      "import os",
      "from anthropic import Anthropic",
      "",
      "client = Anthropic(",
      `    base_url="${url}",`,
      `    api_key=os.environ["${TOKEN_VAR}"],`,
      ")",
      "reply = client.messages.create(",
      '    model="claude-sonnet-5-5",',
      "    max_tokens=512,",
      '    messages=[{"role": "user", "content": "Hello"}],',
      ")",
      "print(reply.content[0].text)",
    ].join("\n"),
    curl: [
      `curl ${url}/v1/messages \\`,
      `  -H "x-api-key: $${TOKEN_VAR}" \\`,
      '  -H "anthropic-version: 2023-06-01" \\',
      '  -H "Content-Type: application/json" \\',
      `  -d '{"model": "claude-sonnet-5-5", "max_tokens": 512, "messages": [{"role": "user", "content": "Hello"}]}'`,
    ].join("\n"),
  };
}

/** A message handed to an agent's builder chat through `?ask=`: the composer starts with it,
 *  and the owner still presses Send. */

/** The longest prefill taken from the link. */
export const MAX_ASK = 2000;

/** The builder chat's prefill from its link's `ask`; "" when there is none. */
export function askPrefill(params: Pick<URLSearchParams, "get"> | null): string {
  return (params?.get("ask") ?? "").slice(0, MAX_ASK);
}

/** The agent's builder chat, opened with `text` in its composer. */
export const builderAskPath = (projectId: string, text: string) =>
  `/agents/new/${encodeURIComponent(projectId)}?ask=${encodeURIComponent(text)}`;

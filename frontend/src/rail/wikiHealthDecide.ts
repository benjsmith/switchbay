/**
 * Rail wiki-health approval: POST the card id to the daemon.
 * WikiHealthRow's "Fix in the background" and "Dismiss" buttons call this.
 */

export const WIKI_HEALTH_DECIDE_URL = "/api/wiki-health/decide";

export type WikiHealthDecision = "approve" | "dismiss";

export type WikiHealthDecideResult =
  | { ok: true }
  | { ok: false; error: string };

export async function submitWikiHealthDecision(
  cardId: string,
  decision: WikiHealthDecision,
  fetchFn: typeof fetch = fetch,
): Promise<WikiHealthDecideResult> {
  const r = await fetchFn(WIKI_HEALTH_DECIDE_URL, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: cardId, decision }),
  });
  if (r.ok) return { ok: true };
  const body = await r.json().catch(() => ({} as { error?: string }));
  return { ok: false, error: body.error || ("HTTP " + r.status) };
}

/**
 * Reads of the daemon that must not change anything on the daemon side.
 *
 * GET routes are read-only: a link on another site can make a browser
 * send one, so none of them builds a graph, refreshes a model list or
 * writes a file. The work those reads used to start now has its own POST
 * route, and these helpers ask for it at the right moment.
 */

type FetchFn = typeof fetch;

type Opts = { signal?: AbortSignal; cache?: RequestCache; fetchFn?: FetchFn };

async function errorOf(r: Response): Promise<string> {
  const body = (await r.json().catch(() => ({}))) as { error?: string };
  return body.error ?? `HTTP ${r.status}`;
}

/**
 * The workspace's graph bundle. GET serves what is cached. With nothing
 * cached the daemon answers 404 needs_build and POST /api/graph/refresh
 * builds it. A cached bundle is revalidated in the background by the
 * same POST, which answers 202 at once.
 */
export async function loadGraph<T>(
  workspace: string | null,
  opts: Opts = {},
): Promise<T> {
  const f = opts.fetchFn ?? fetch;
  const qs = workspace ? `?workspace=${encodeURIComponent(workspace)}` : "";
  let r = await f(`/api/graph/data${qs}`, { signal: opts.signal, cache: opts.cache });
  if (r.status === 404) {
    const body = (await r.clone().json().catch(() => ({}))) as { needs_build?: boolean };
    if (body.needs_build) {
      r = await f(`/api/graph/refresh${qs}`, { method: "POST", signal: opts.signal });
    }
  } else if (r.ok) {
    void f(`/api/graph/refresh${qs}`, { method: "POST" }).catch(() => undefined);
  }
  if (!r.ok) throw new Error(await errorOf(r));
  return (await r.json()) as T;
}

type ProviderRow = { has_key?: boolean; models_fresh?: boolean };

/**
 * The provider list. GET reports each model list and whether it is
 * fresh. When a provider with a key has a stale list, POST
 * /api/llm/providers/refresh fetches it and the list is read again.
 */
export async function loadProviders<T extends { providers?: ProviderRow[] }>(
  opts: { fetchFn?: FetchFn } = {},
): Promise<T> {
  const f = opts.fetchFn ?? fetch;
  const read = async () => (await (await f("/api/llm/providers")).json()) as T;
  const first = await read();
  const rows = Array.isArray(first?.providers) ? first.providers : [];
  if (!rows.some((p) => p.has_key && p.models_fresh === false)) return first;
  try {
    const r = await f("/api/llm/providers/refresh", { method: "POST" });
    if (!r.ok) return first;
  } catch {
    return first;
  }
  return read();
}

/** Record that the editor opened a file, so a later outside edit is noticed. */
export function reportFileOpened(
  path: string,
  kind: "page" | "file",
  fetchFn: FetchFn = fetch,
): Promise<void> {
  return postJson("/api/file/opened", { path, kind }, fetchFn);
}

/** Start downloading a cloud-sync placeholder before the next read. */
export function requestHydration(
  path: string,
  kind: "page" | "file",
  fetchFn: FetchFn = fetch,
): Promise<void> {
  return postJson("/api/file/hydrate", { path, kind }, fetchFn);
}

/** Write the figure pages of plots that have none, before listing them. */
export function backfillFigurePages(fetchFn: FetchFn = fetch): Promise<void> {
  return postJson("/api/plots/backfill", {}, fetchFn);
}

async function postJson(url: string, body: unknown, f: FetchFn): Promise<void> {
  try {
    await f(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    /* best effort: the read it accompanies already succeeded */
  }
}

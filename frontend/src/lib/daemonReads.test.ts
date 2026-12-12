import assert from "node:assert/strict";
import { test } from "node:test";
import {
  backfillFigurePages,
  loadGraph,
  loadProviders,
  reportFileOpened,
  requestHydration,
} from "./daemonReads.ts";

type Call = { url: string; method: string; body?: string };

function fakeFetch(
  routes: Record<string, () => Response | Promise<Response>>,
  calls: Call[],
): typeof fetch {
  return (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    calls.push({ url, method, body: init?.body as string | undefined });
    const make = routes[`${method} ${url.split("?")[0]}`];
    if (!make) return new Response("{}", { status: 599 });
    return make();
  }) as typeof fetch;
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

test("a cached graph is read with GET and revalidated with POST", async () => {
  const calls: Call[] = [];
  const f = fakeFetch({
    "GET /api/graph/data": () => json({ nodes: [1] }),
    "POST /api/graph/refresh": () => json({ status: "revalidating" }, 202),
  }, calls);
  const data = await loadGraph<{ nodes: number[] }>("/w", { fetchFn: f });
  assert.deepEqual(data, { nodes: [1] });
  assert.deepEqual(
    calls.map((c) => `${c.method} ${c.url}`),
    [
      "GET /api/graph/data?workspace=%2Fw",
      "POST /api/graph/refresh?workspace=%2Fw",
    ],
  );
});

test("a graph that was never built is built by POST, not by the read", async () => {
  const calls: Call[] = [];
  const f = fakeFetch({
    "GET /api/graph/data": () => json({ error: "no graph built yet", needs_build: true }, 404),
    "POST /api/graph/refresh": () => json({ nodes: [2] }),
  }, calls);
  const data = await loadGraph<{ nodes: number[] }>(null, { fetchFn: f });
  assert.deepEqual(data, { nodes: [2] });
  assert.deepEqual(calls.map((c) => c.method), ["GET", "POST"]);
});

test("a failed graph build surfaces the daemon's message", async () => {
  const f = fakeFetch({
    "GET /api/graph/data": () => json({ needs_build: true }, 404),
    "POST /api/graph/refresh": () => json({ error: "no wiki/ in workspace" }, 404),
  }, []);
  await assert.rejects(loadGraph(null, { fetchFn: f }), /no wiki\/ in workspace/);
});

test("fresh model lists are not refreshed", async () => {
  const calls: Call[] = [];
  const f = fakeFetch({
    "GET /api/llm/providers": () => json({ providers: [{ has_key: true, models_fresh: true }] }),
  }, calls);
  await loadProviders({ fetchFn: f });
  assert.deepEqual(calls.map((c) => c.method), ["GET"]);
});

test("a stale model list is refreshed with POST, then read again", async () => {
  const calls: Call[] = [];
  let fresh = false;
  const f = fakeFetch({
    "GET /api/llm/providers": () => json({ providers: [{ has_key: true, models_fresh: fresh }] }),
    "POST /api/llm/providers/refresh": () => { fresh = true; return json({ ok: true }); },
  }, calls);
  const body = await loadProviders<{ providers: { models_fresh: boolean }[] }>({ fetchFn: f });
  assert.deepEqual(calls.map((c) => c.method), ["GET", "POST", "GET"]);
  assert.equal(body.providers[0]?.models_fresh, true);
});

test("opening, hydrating and backfilling are POSTs with a JSON body", async () => {
  const calls: Call[] = [];
  const f = fakeFetch({
    "POST /api/file/opened": () => json({ ok: true }),
    "POST /api/file/hydrate": () => json({ ok: true }, 202),
    "POST /api/plots/backfill": () => json({ ok: true }),
  }, calls);
  await reportFileOpened("a.md", "page", f);
  await requestHydration("b.txt", "file", f);
  await backfillFigurePages(f);
  assert.deepEqual(calls.map((c) => `${c.method} ${c.url}`), [
    "POST /api/file/opened", "POST /api/file/hydrate", "POST /api/plots/backfill",
  ]);
  assert.deepEqual(JSON.parse(calls[0]?.body ?? "{}"), { path: "a.md", kind: "page" });
  assert.deepEqual(JSON.parse(calls[1]?.body ?? "{}"), { path: "b.txt", kind: "file" });
});

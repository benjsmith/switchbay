import assert from "node:assert/strict";
import { test } from "node:test";
import { embedFetchShimScript } from "../widgets/embed/embedMount.ts";
import {
  submitWikiHealthDecision,
  WIKI_HEALTH_DECIDE_URL,
} from "./wikiHealthDecide.ts";

type Call = { url: string; method: string; body?: string; headers?: HeadersInit };

function fakeFetch(
  handler: (url: string, init?: RequestInit) => Response | Promise<Response>,
  calls: Call[],
): typeof fetch {
  return (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    calls.push({
      url,
      method: init?.method ?? "GET",
      body: init?.body as string | undefined,
      headers: init?.headers,
    });
    return handler(url, init);
  }) as typeof fetch;
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

test("Fix in the background posts approve to /api/wiki-health/decide", async () => {
  const calls: Call[] = [];
  const f = fakeFetch(() => json({ ok: true, status: "started", findings: 3 }), calls);
  const result = await submitWikiHealthDecision("wh-abc123", "approve", f);
  assert.deepEqual(result, { ok: true });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, WIKI_HEALTH_DECIDE_URL);
  assert.equal(calls[0].url, "/api/wiki-health/decide");
  assert.equal(calls[0].method, "POST");
  assert.equal(calls[0].body, JSON.stringify({ id: "wh-abc123", decision: "approve" }));
  assert.deepEqual(calls[0].headers, { "Content-Type": "application/json" });
});

test("Dismiss posts dismiss to the same wiki-health decide route", async () => {
  const calls: Call[] = [];
  const f = fakeFetch(() => json({ ok: true, status: "dismissed" }), calls);
  const result = await submitWikiHealthDecision("wh-abc123", "dismiss", f);
  assert.deepEqual(result, { ok: true });
  assert.equal(calls[0].method, "POST");
  assert.equal(calls[0].url, "/api/wiki-health/decide");
  assert.equal(calls[0].body, JSON.stringify({ id: "wh-abc123", decision: "dismiss" }));
});

test("a 404 from decide surfaces the daemon error on the card", async () => {
  const calls: Call[] = [];
  const f = fakeFetch(
    () => json({ error: "no pending wiki health fix with that id" }, 404),
    calls,
  );
  const result = await submitWikiHealthDecision("wh-missing", "approve", f);
  assert.deepEqual(result, {
    ok: false,
    error: "no pending wiki health fix with that id",
  });
  assert.equal(calls[0].url, "/api/wiki-health/decide");
  assert.equal(calls[0].method, "POST");
});

test("a non-JSON error response falls back to the HTTP status", async () => {
  const f = fakeFetch(
    () => new Response("Not Found", { status: 404, statusText: "Not Found" }),
    [],
  );
  const result = await submitWikiHealthDecision("wh-abc123", "approve", f);
  assert.deepEqual(result, { ok: false, error: "HTTP 404" });
});

test("Graph fetch shim leaves wiki-health decide on the daemon", async () => {
  const shim = embedFetchShimScript("/embed/ce");
  assert.ok(shim.content);
  const calls: string[] = [];
  const g = globalThis as typeof globalThis & {
    window: any;
    fetch: typeof fetch;
  };
  const originalWindow = g.window;
  const originalFetch = g.fetch;
  g.window = g;
  g.fetch = (async (input: RequestInfo | URL) => {
    calls.push(typeof input === "string" ? input : String((input as Request).url ?? input));
    return json({ ok: true, status: "started" });
  }) as typeof fetch;
  // eslint-disable-next-line no-eval
  eval(shim.content!);
  try {
    const result = await submitWikiHealthDecision("wh-abc123", "approve", g.fetch);
    assert.deepEqual(result, { ok: true });
    assert.deepEqual(calls, ["/api/wiki-health/decide"]);
  } finally {
    g.window.__syEmbedReleaseFetch?.();
    g.window = originalWindow;
    g.fetch = originalFetch;
  }
});

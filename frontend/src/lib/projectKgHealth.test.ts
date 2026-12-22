import assert from "node:assert/strict";
import { test } from "node:test";
import {
  PROJECT_KG_CHECK_NOW_URL,
  PROJECT_KG_HEALTH_STATUS_URL,
  currentStateBannerCollapsed,
  currentStateBannerStartsCollapsed,
  fetchPageCurrentState,
  pageStateUrl,
  postCheckNow,
  refreshAfterCheckNow,
} from "./projectKgHealth.ts";

test("Current State banner is collapsed by default with 0 recorded changes", () => {
  assert.equal(currentStateBannerStartsCollapsed(0), true);
  assert.equal(currentStateBannerCollapsed(0), true);
  assert.equal(currentStateBannerCollapsed(0, false), true);
});

test("Current State banner is expandable when the page has recorded changes", () => {
  assert.equal(currentStateBannerStartsCollapsed(1), false);
  assert.equal(currentStateBannerCollapsed(2), false);
  assert.equal(currentStateBannerCollapsed(2, false), true);
  assert.equal(currentStateBannerCollapsed(0, true), false);
});

test("Check now posts to the wiki health check-now route", async () => {
  const calls: { url: string; method?: string }[] = [];
  const fetchImpl = (async (url: string, init?: RequestInit) => {
    calls.push({ url: String(url), method: init?.method });
    return new Response(JSON.stringify({ ok: true, started: true }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;
  const result = await postCheckNow(fetchImpl);
  assert.equal(result.ok, true);
  assert.equal(result.started, true);
  assert.deepEqual(calls, [{ url: PROJECT_KG_CHECK_NOW_URL, method: "POST" }]);
});

test("page state fetch keeps a zero-block banner collapsed", async () => {
  const fetchImpl = (async (url: string) => {
    assert.equal(String(url), pageStateUrl("preview.md"));
    return new Response(JSON.stringify({
      companion: true,
      page: "preview.md",
      errata_count: 0,
      change_count: 0,
      collapsed_default: true,
      claims: [{ claim: "A.", statement: "A.", page: "wiki/preview.md", errata: "" }],
    }), { status: 200, headers: { "Content-Type": "application/json" } });
  }) as typeof fetch;
  const state = await fetchPageCurrentState("preview.md", fetchImpl);
  assert.equal(state.errata_count, 0);
  assert.equal(state.change_count, 0);
  assert.equal(state.collapsed_default, true);
  assert.equal(currentStateBannerStartsCollapsed(state.change_count), true);
  assert.equal(state.companion, true);
});

test("non-companion pages are marked so the banner stays hidden", async () => {
  const fetchImpl = (async () => new Response(JSON.stringify({
    companion: false,
    page: "docs/README.md",
    errata_count: 0,
    collapsed_default: true,
    claims: [],
  }), { status: 200, headers: { "Content-Type": "application/json" } })) as typeof fetch;
  const state = await fetchPageCurrentState("docs/README.md", fetchImpl);
  assert.equal(state.companion, false);
});

test("Check now reports a network failure instead of throwing", async () => {
  const fetchImpl = (async () => {
    throw new Error("offline");
  }) as typeof fetch;
  const result = await postCheckNow(fetchImpl);
  assert.equal(result.ok, false);
  assert.equal(result.error, "offline");
});

test("Check now waits for the health pass and refreshes Current State", async () => {
  const calls: string[] = [];
  let healthPolls = 0;
  let reloaded = 0;
  const fetchImpl = (async (url: string, init?: RequestInit) => {
    const href = String(url);
    calls.push(`${init?.method || "GET"} ${href}`);
    if (href === PROJECT_KG_CHECK_NOW_URL) {
      return new Response(JSON.stringify({ ok: true, started: true, running: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (href === PROJECT_KG_HEALTH_STATUS_URL) {
      healthPolls += 1;
      return new Response(JSON.stringify({ running: healthPolls < 2 }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (href === pageStateUrl("preview.md")) {
      return new Response(JSON.stringify({
        companion: true,
        page: "preview.md",
        errata_count: 0,
        change_count: 1,
        collapsed_default: false,
        claims: [{
          claim: "A.",
          statement: "Updated after Check now.",
          page: "wiki/preview.md",
          errata: "",
        }],
      }), { status: 200, headers: { "Content-Type": "application/json" } });
    }
    throw new Error(`unexpected fetch ${href}`);
  }) as typeof fetch;

  const result = await refreshAfterCheckNow({
    page: "preview.md",
    dirty: false,
    fetchImpl,
    reloadPage: () => { reloaded += 1; },
    intervalMs: 1,
    sleep: async () => {},
  });

  assert.equal(result.ok, true);
  assert.equal(result.reloaded, true);
  assert.equal(result.reloadPrompt, false);
  assert.equal(reloaded, 1);
  assert.equal(result.pageState?.change_count, 1);
  assert.equal(result.pageState?.claims[0]?.statement, "Updated after Check now.");
  assert.ok(healthPolls >= 2);
  assert.equal(calls[0], `POST ${PROJECT_KG_CHECK_NOW_URL}`);
});

test("Check now leaves a dirty editor alone and asks to reload", async () => {
  let reloaded = 0;
  const fetchImpl = (async (url: string) => {
    const href = String(url);
    if (href === PROJECT_KG_CHECK_NOW_URL) {
      return new Response(JSON.stringify({ ok: true, started: true, running: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (href === PROJECT_KG_HEALTH_STATUS_URL) {
      return new Response(JSON.stringify({ running: false }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    return new Response(JSON.stringify({
      companion: true,
      page: "preview.md",
      errata_count: 0,
      change_count: 1,
      collapsed_default: false,
      claims: [],
    }), { status: 200, headers: { "Content-Type": "application/json" } });
  }) as typeof fetch;

  const result = await refreshAfterCheckNow({
    page: "preview.md",
    dirty: true,
    fetchImpl,
    reloadPage: () => { reloaded += 1; },
    intervalMs: 1,
    sleep: async () => {},
  });

  assert.equal(result.ok, true);
  assert.equal(result.reloaded, false);
  assert.equal(result.reloadPrompt, true);
  assert.equal(reloaded, 0);
  assert.equal(result.pageState?.change_count, 1);
});

test("Check now does not overwrite edits that start while the pass is running", async () => {
  let dirty = false;
  let reloaded = 0;
  let healthPolls = 0;
  const fetchImpl = (async (url: string) => {
    const href = String(url);
    if (href === PROJECT_KG_CHECK_NOW_URL) {
      return new Response(JSON.stringify({ ok: true, started: true, running: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (href === PROJECT_KG_HEALTH_STATUS_URL) {
      healthPolls += 1;
      if (healthPolls === 1) dirty = true;
      return new Response(JSON.stringify({ running: healthPolls < 2 }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    return new Response(JSON.stringify({
      companion: true,
      page: "preview.md",
      errata_count: 0,
      change_count: 1,
      collapsed_default: false,
      claims: [],
    }), { status: 200, headers: { "Content-Type": "application/json" } });
  }) as typeof fetch;

  const result = await refreshAfterCheckNow({
    page: "preview.md",
    dirty: false,
    getDirty: () => dirty,
    fetchImpl,
    reloadPage: () => { reloaded += 1; },
    intervalMs: 1,
    sleep: async () => {},
  });

  assert.equal(dirty, true);
  assert.equal(result.ok, true);
  assert.equal(result.reloaded, false);
  assert.equal(result.reloadPrompt, true);
  assert.equal(reloaded, 0);
});

test("Check now discards results after the open page changes", async () => {
  let page = "preview.md";
  let reloaded = 0;
  let healthPolls = 0;
  const fetchImpl = (async (url: string) => {
    const href = String(url);
    if (href === PROJECT_KG_CHECK_NOW_URL) {
      return new Response(JSON.stringify({ ok: true, started: true, running: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (href === PROJECT_KG_HEALTH_STATUS_URL) {
      healthPolls += 1;
      if (healthPolls === 1) page = "other.md";
      return new Response(JSON.stringify({ running: healthPolls < 2 }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    return new Response(JSON.stringify({
      companion: true,
      page: "preview.md",
      errata_count: 0,
      change_count: 2,
      collapsed_default: false,
      claims: [{ claim: "Old.", statement: "Current.", page: "wiki/preview.md", errata: "" }],
    }), { status: 200, headers: { "Content-Type": "application/json" } });
  }) as typeof fetch;

  const result = await refreshAfterCheckNow({
    page: "preview.md",
    getPage: () => page,
    fetchImpl,
    reloadPage: () => { reloaded += 1; },
    intervalMs: 1,
    sleep: async () => {},
  });

  assert.equal(page, "other.md");
  assert.equal(result.discarded, true);
  assert.equal(result.reloaded, false);
  assert.equal(result.pageState, null);
  assert.equal(reloaded, 0);
});

test("Check now reports a timeout instead of claiming the page updated", async () => {
  const fetchImpl = (async (url: string) => {
    const href = String(url);
    if (href === PROJECT_KG_CHECK_NOW_URL) {
      return new Response(JSON.stringify({ ok: true, started: true, running: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    return new Response(JSON.stringify({ running: true }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;

  const result = await refreshAfterCheckNow({
    page: "preview.md",
    fetchImpl,
    timeoutMs: 0,
    intervalMs: 1,
    sleep: async () => {},
  });

  assert.equal(result.ok, false);
  assert.equal(result.error, "Health pass still running");
  assert.equal(result.reloaded, false);
});

test("Check now reports a page-state fetch failure instead of claiming Updated", async () => {
  const fetchImpl = (async (url: string) => {
    const href = String(url);
    if (href === PROJECT_KG_CHECK_NOW_URL) {
      return new Response(JSON.stringify({ ok: true, started: true, running: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (href === PROJECT_KG_HEALTH_STATUS_URL) {
      return new Response(JSON.stringify({ running: false }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    return new Response(JSON.stringify({ error: "unavailable" }), {
      status: 503,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;

  const result = await refreshAfterCheckNow({
    page: "preview.md",
    fetchImpl,
    intervalMs: 1,
    sleep: async () => {},
  });

  assert.equal(result.ok, false);
  assert.equal(result.error, "HTTP 503");
  assert.equal(result.pageState, null);
});

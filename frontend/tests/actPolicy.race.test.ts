import assert from "node:assert/strict";
import {
  applyActPolicy,
  bindActPolicy,
  getActPolicy,
  loadActPolicy,
  setActMode,
} from "../src/lib/actPolicy.ts";

type FetchCall = { url: string; method: string; body?: string };
const calls: FetchCall[] = [];
let pending: Array<(r: { ok: boolean; status: number; json: () => Promise<unknown> }) => void> = [];

function jsonResp(ok: boolean, body: unknown, status = ok ? 200 : 500) {
  return { ok, status, json: async () => body };
}

globalThis.fetch = ((url: string | URL, init?: RequestInit) => {
  const href = String(url);
  const method = String(init?.method || "GET").toUpperCase();
  calls.push({ url: href, method, body: typeof init?.body === "string" ? init.body : undefined });
  return new Promise((resolve) => {
    pending.push(resolve);
  });
}) as typeof fetch;

function flush(ok: boolean, body: unknown, status?: number) {
  const resolve = pending.shift();
  assert.ok(resolve, "expected a pending fetch");
  resolve(jsonResp(ok, body, status));
}

function tick() {
  return new Promise((r) => setTimeout(r, 0));
}

{
  bindActPolicy("/ws-a", { browser: false, computer: true, admin_allows: true });
  const save = setActMode("browser", true);
  flush(true, {
    browser: true,
    computer: true,
    admin_allows: true,
    workspace: "/ws-a",
    model_warning: null,
  });
  await save;
  assert.equal(getActPolicy().browser, true);
  assert.equal(getActPolicy().computer, true, "saving browser must keep computer");
  const sent = JSON.parse(calls[0]!.body || "{}");
  assert.equal(sent.browser, true);
  assert.equal("computer" in sent, false);
  assert.equal(sent.workspace, "/ws-a");
}

{
  calls.length = 0;
  pending = [];
  bindActPolicy("/ws-a", { browser: false, computer: false, admin_allows: true });
  const first = setActMode("browser", true);
  const second = setActMode("computer", true);
  flush(true, { browser: true, computer: false, admin_allows: true, workspace: "/ws-a" });
  await first;
  flush(true, { browser: true, computer: true, admin_allows: true, workspace: "/ws-a" });
  await second;
  assert.equal(getActPolicy().browser, true);
  assert.equal(getActPolicy().computer, true, "later in-flight save must win");
}

{
  calls.length = 0;
  pending = [];
  bindActPolicy("/ws-a", { browser: true, computer: false, admin_allows: true });
  const load = loadActPolicy("/ws-a");
  applyActPolicy({
    browser: false,
    computer: true,
    admin_allows: true,
    workspace: "/ws-a",
    model_warning: "The model selection is unlikely to handle the selected modes (computer use).",
  });
  flush(true, { browser: true, computer: false, admin_allows: true, workspace: "/ws-a" });
  await load;
  assert.equal(getActPolicy().computer, true, "stale load must not clobber a newer policy");
  assert.match(getActPolicy().model_warning || "", /unlikely to handle the selected modes/);
}

await tick();
console.log("actPolicy.race.test.ts ok");

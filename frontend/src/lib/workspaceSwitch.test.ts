import assert from "node:assert/strict";
import { test } from "node:test";
import {
  helloMatchesPendingSwitch,
  onWorkspaceSwitchFailed,
  onWorkspaceSwitching,
  pendingWorkspacePath,
  resetWorkspaceSwitchForTests,
  settleWorkspaceSwitch,
  switchWorkspace,
} from "./workspaceSwitch.ts";

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => { resolve = res; });
  return { promise, resolve };
}

test("selecting a workspace paints immediately, before the slow switch returns", async () => {
  resetWorkspaceSwitchForTests();
  const painted: string[] = [];
  onWorkspaceSwitching((path) => { painted.push(path); });
  const gate = deferred<Response>();
  const fetchFn = (async () => gate.promise) as typeof fetch;
  const pending = switchWorkspace("/wiki/biocure", { current: "/wiki/home", fetchFn });
  assert.deepEqual(painted, ["/wiki/biocure"]);
  assert.equal(pendingWorkspacePath(), "/wiki/biocure");
  gate.resolve(new Response(JSON.stringify({ ok: true }), { status: 200 }));
  const result = await pending;
  assert.equal(result.ok, true);
  settleWorkspaceSwitch("/wiki/biocure", false);
  assert.equal(pendingWorkspacePath(), null);
});

test("progressive hydration stays pending until hello reports hydrating false", async () => {
  resetWorkspaceSwitchForTests();
  const fetchFn = (async () => new Response(JSON.stringify({ ok: true }), { status: 200 })) as typeof fetch;
  await switchWorkspace("/wiki/biocure", { current: "/wiki/home", fetchFn });
  settleWorkspaceSwitch("/wiki/biocure", true);
  assert.equal(pendingWorkspacePath(), "/wiki/biocure");
  settleWorkspaceSwitch("/wiki/biocure", false);
  assert.equal(pendingWorkspacePath(), null);
});

test("a failed switch reverts and reports the error", async () => {
  resetWorkspaceSwitchForTests();
  const failures: { previous: string | null; error: string }[] = [];
  onWorkspaceSwitchFailed((_path, previous, error) => {
    failures.push({ previous, error });
  });
  const fetchFn = (async () => new Response(JSON.stringify({ error: "nope" }), { status: 400 })) as typeof fetch;
  const result = await switchWorkspace("/wiki/biocure", { current: "/wiki/home", fetchFn });
  assert.equal(result.ok, false);
  if (!result.ok && !result.stale) assert.equal(result.error, "nope");
  assert.deepEqual(failures, [{ previous: "/wiki/home", error: "nope" }]);
  assert.equal(pendingWorkspacePath(), null);
});

test("hello paths match after trailing-slash normalization", async () => {
  resetWorkspaceSwitchForTests();
  const gate = deferred<Response>();
  const fetchFn = (async () => gate.promise) as typeof fetch;
  const pending = switchWorkspace("/wiki/biocure/", { current: "/wiki/home", fetchFn });
  assert.equal(helloMatchesPendingSwitch("/wiki/biocure"), true);
  assert.equal(helloMatchesPendingSwitch("/wiki/other"), false);
  gate.resolve(new Response(JSON.stringify({ ok: true }), { status: 200 }));
  await pending;
});

test("a completed switch stops gating later hellos", async () => {
  resetWorkspaceSwitchForTests();
  const fetchFn = (async () => new Response(JSON.stringify({ ok: true }), { status: 200 })) as typeof fetch;
  await switchWorkspace("/wiki/biocure", { current: "/wiki/home", fetchFn });
  assert.equal(helloMatchesPendingSwitch("/wiki/other"), true);
});

test("a 409 switch reverts instead of sticking on Loading", async () => {
  resetWorkspaceSwitchForTests();
  const failures: string[] = [];
  onWorkspaceSwitchFailed((_path, _previous, error) => { failures.push(error); });
  const fetchFn = (async () => new Response(JSON.stringify({ stale: true }), { status: 409 })) as typeof fetch;
  const result = await switchWorkspace("/wiki/biocure", { current: "/wiki/home", fetchFn });
  assert.equal(result.ok, false);
  if (!result.ok) assert.equal(result.stale, undefined);
  assert.deepEqual(failures, ["stale switch"]);
  assert.equal(pendingWorkspacePath(), null);
});

test("a daemon restart resets hello ordering", () => {
  resetWorkspaceSwitchForTests();
  assert.equal(helloMatchesPendingSwitch("/wiki/home", 4, "boot-a"), true);
  assert.equal(helloMatchesPendingSwitch("/wiki/home", 1, "boot-a"), false);
  assert.equal(helloMatchesPendingSwitch("/wiki/home", 1, "boot-b"), true);
});

test("a reloaded page can switch again against a seq-enforcing daemon", async () => {
  const previousStorage = globalThis.sessionStorage;
  const store = new Map<string, string>();
  Object.defineProperty(globalThis, "sessionStorage", {
    configurable: true,
    value: {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => { store.set(key, value); },
    },
  });
  try {
    const last = new Map<string, number>();
    const ids: string[] = [];
    const fetchFn = (async (_input: RequestInfo | URL, init?: RequestInit) => {
      const body = JSON.parse(String(init?.body ?? "{}")) as { client_id?: string; seq?: number };
      const client = String(body.client_id || "");
      ids.push(client);
      const prev = last.get(client) ?? 0;
      if (typeof body.seq === "number" && body.seq < prev) {
        return new Response(JSON.stringify({ stale: true, error: "stale switch" }), { status: 409 });
      }
      last.set(client, Number(body.seq || 0));
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    }) as typeof fetch;

    const loadPage = (tag: string) => import("./workspaceSwitch.ts?page=" + tag) as Promise<typeof import("./workspaceSwitch.ts")>;
    const first = await loadPage("load-1");
    first.resetWorkspaceSwitchForTests();
    for (const path of ["/wiki/a", "/wiki/b", "/wiki/a"]) {
      const result = await first.switchWorkspace(path, { current: "/wiki/home", fetchFn });
      assert.equal(result.ok, true);
    }

    const reloaded = await loadPage("load-2");
    reloaded.resetWorkspaceSwitchForTests();
    const result = await reloaded.switchWorkspace("/wiki/biocure", { current: "/wiki/home", fetchFn });
    assert.equal(result.ok, true);
    assert.equal(ids.length, 4);
    assert.notEqual(ids[0], ids[3]);
    assert.notEqual(first.workspaceSwitchClientId(), reloaded.workspaceSwitchClientId());
  } finally {
    if (previousStorage === undefined) {
      Reflect.deleteProperty(globalThis, "sessionStorage");
    } else {
      Object.defineProperty(globalThis, "sessionStorage", {
        configurable: true,
        value: previousStorage,
      });
    }
  }
});

test("rapid A then B ignores the stale A response and settles on B", async () => {
  resetWorkspaceSwitchForTests();
  const painted: string[] = [];
  onWorkspaceSwitching((path) => { painted.push(path); });
  const gateA = deferred<Response>();
  const gateB = deferred<Response>();
  const fetchFn = (async (_input: RequestInfo | URL, init?: RequestInit) => {
    const body = JSON.parse(String(init?.body ?? "{}")) as { path?: string };
    if (body.path === "/wiki/a") return gateA.promise;
    return gateB.promise;
  }) as typeof fetch;

  const first = switchWorkspace("/wiki/a", { current: "/wiki/home", fetchFn });
  const second = switchWorkspace("/wiki/b", { current: "/wiki/a", fetchFn });
  assert.deepEqual(painted, ["/wiki/a", "/wiki/b"]);
  assert.equal(helloMatchesPendingSwitch("/wiki/a"), false);
  assert.equal(helloMatchesPendingSwitch("/wiki/b"), true);

  gateA.resolve(new Response(JSON.stringify({ ok: true }), { status: 200 }));
  const stale = await first;
  assert.equal(stale.ok, false);
  if (!stale.ok) assert.equal(stale.stale, true);
  assert.equal(pendingWorkspacePath(), "/wiki/b");

  gateB.resolve(new Response(JSON.stringify({ ok: true }), { status: 200 }));
  const latest = await second;
  assert.equal(latest.ok, true);
  settleWorkspaceSwitch("/wiki/b", false);
  assert.equal(pendingWorkspacePath(), null);
});

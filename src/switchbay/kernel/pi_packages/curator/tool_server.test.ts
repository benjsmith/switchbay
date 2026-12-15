// Node tests for the Pi pack's tool-server client.
// Run: node --experimental-strip-types --test src/switchbay/kernel/pi_packages/curator/tool_server.test.ts
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtempSync, writeFileSync, readFileSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { ToolServer, renderResult, type Spawner } from "./tool_server.ts";

// A fake server in Python that speaks the same protocol. Behaviour is
// picked per call by the tool name.
const FAKE = String.raw`
import json, os, subprocess, sys, time
pidfile = os.environ.get("FAKE_PIDS")
for line in sys.stdin:
    req = json.loads(line)
    tool = req["tool"]
    if tool == "exit":
        sys.exit(3)
    if tool == "hang":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        open(pidfile, "w").write(f"{os.getpid()} {child.pid}")
        time.sleep(60)
    if tool == "noise":
        sys.stdout.write("not json\n")
    out = {"id": req["id"], "outcome": "ok", "result": {"tool": tool, "pid": os.getpid()}}
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()
`;

function fakeServer(restartLimit = 3) {
  const dir = mkdtempSync(join(tmpdir(), "pi-ts-"));
  const script = join(dir, "fake.py");
  writeFileSync(script, FAKE);
  const pids = join(dir, "pids");
  let spawns = 0;
  const spawner: Spawner = (_args, cwd) => {
    spawns += 1;
    return spawn("python3", [script], {
      cwd, detached: true, stdio: ["pipe", "pipe", "pipe"],
      env: { ...process.env, FAKE_PIDS: pids },
    });
  };
  const server = new ToolServer({ workspace: dir, restartLimit, killGraceMs: 200, spawner });
  return { server, pids, spawns: () => spawns };
}

function alive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

async function waitFor(check: () => boolean, ms: number): Promise<void> {
  const end = Date.now() + ms;
  while (!check()) {
    if (Date.now() > end) throw new Error("condition not met");
    await new Promise((r) => setTimeout(r, 20));
  }
}

test("one process answers many calls in order", async () => {
  const { server, spawns } = fakeServer();
  const [a, b] = await Promise.all([server.call("one", {}), server.call("noise", {})]);
  const c = await server.call("three", {});
  for (const r of [a, b, c]) assert.equal(r.kind, "answered");
  assert.equal(spawns(), 1);
  if (a.kind === "answered" && c.kind === "answered") {
    assert.deepEqual((a.result as { tool: string }).tool, "one");
    assert.equal((a.result as { pid: number }).pid, (c.result as { pid: number }).pid);
  }
  server.shutdown();
});

test("a crash interrupts the running call and the next call respawns", async () => {
  const { server, spawns } = fakeServer();
  const r = await server.call("exit", {});
  assert.equal(r.kind, "interrupted");
  if (r.kind === "interrupted") assert.equal(r.started, true);
  const next = await server.call("after", {});
  assert.equal(next.kind, "answered");
  assert.equal(spawns(), 2);
  server.shutdown();
});

test("crash loops stop at the restart limit", async () => {
  const { server, spawns } = fakeServer(2);
  assert.equal((await server.call("exit", {})).kind, "interrupted");
  assert.equal((await server.call("exit", {})).kind, "interrupted");
  const r = await server.call("ok", {});
  assert.equal(r.kind, "unavailable");
  assert.equal(spawns(), 2);
});

test("abort kills the whole process group and reports which call started", async () => {
  const { server, pids } = fakeServer();
  const ctl = new AbortController();
  const running = server.call("hang", {}, ctl.signal);
  const queued = server.call("later", {});
  await waitFor(() => existsSync(pids) && readFileSync(pids, "utf8").includes(" "), 5000);
  const [serverPid, grandchild] = readFileSync(pids, "utf8").split(" ").map(Number);
  ctl.abort();
  const [r1, r2] = await Promise.all([running, queued]);
  assert.deepEqual(r1, { kind: "interrupted", started: true, reason: "aborted" });
  assert.deepEqual(r2, { kind: "interrupted", started: false, reason: "aborted" });
  await waitFor(() => !alive(serverPid) && !alive(grandchild), 5000);
});

test("an already aborted signal never starts the call", async () => {
  const { server, spawns } = fakeServer();
  const ctl = new AbortController();
  ctl.abort();
  const r = await server.call("x", {}, ctl.signal);
  assert.equal(r.kind, "interrupted");
  assert.equal(spawns(), 0);
});

test("renderResult shows only the tool result and flags errors", () => {
  assert.deepEqual(
    renderResult({ kind: "answered", outcome: "ok", result: { a: 1 }, error: "" }),
    { text: '{"a":1}', isError: false },
  );
  assert.deepEqual(
    renderResult({ kind: "answered", outcome: "refused", result: undefined, error: "not allowed" }),
    { text: "refused: not allowed", isError: true },
  );
  assert.equal(
    renderResult({ kind: "interrupted", started: true, reason: "aborted" }).text,
    "interrupted, may have partially run: aborted",
  );
  assert.equal(renderResult({ kind: "unavailable", reason: "x" }).isError, true);
});

test("renderResult passes a skipped call's recorded result through as a non-error", () => {
  assert.deepEqual(
    renderResult({
      kind: "answered", outcome: "skipped",
      result: { text: "run_command already ran with these arguments" }, error: "",
    }),
    { text: "run_command already ran with these arguments", isError: false },
  );
});

/**
 * Client for switchbay.pi_tool_server: one Python process per Pi session.
 *
 * The server answers JSON-line requests one at a time, in order, so the
 * oldest pending call is the one running and the rest have not started.
 * That lets an abort say honestly which call may have partially run.
 *
 * The child gets its own process group. Abort, session shutdown and Pi
 * exit kill the whole group (SIGTERM, then SIGKILL after a grace), so no
 * tool grandchild outlives Pi.
 */
import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";

export type Outcome = "ok" | "tool_error" | "skipped" | "refused" | "bad_request" | "crashed";

export type CallResult =
  | { kind: "answered"; outcome: Outcome; result: unknown; error: string }
  | { kind: "interrupted"; started: boolean; reason: string }
  | { kind: "unavailable"; reason: string };

type Pending = { id: string; settle: (r: CallResult) => void };

export type Spawner = (args: string[], cwd: string) => ChildProcessWithoutNullStreams;

export type ServerConfig = {
  workspace: string;
  // Crashes in a row (no answer in between) before the pack gives up.
  restartLimit: number;
  killGraceMs: number;
  spawner: Spawner;
};

const MAX_STDERR = 4000;

export function defaultSpawner(python: string): Spawner {
  return (args, cwd) => {
    const env = { ...process.env };
    if (process.env.SWITCHBAY_SRC) env.PYTHONPATH = process.env.SWITCHBAY_SRC;
    return spawn(python, args, { cwd, env, detached: true, stdio: ["pipe", "pipe", "pipe"] });
  };
}

export function killGroup(child: ChildProcessWithoutNullStreams, graceMs: number): void {
  const pid = child.pid;
  if (pid === undefined || child.exitCode !== null || child.signalCode !== null) return;
  const send = (sig: NodeJS.Signals) => {
    try {
      process.kill(-pid, sig);
    } catch {
      // The group is already gone.
    }
  };
  send("SIGTERM");
  const timer = setTimeout(() => send("SIGKILL"), graceMs);
  timer.unref();
  child.once("exit", () => clearTimeout(timer));
}

export class ToolServer {
  private child: ChildProcessWithoutNullStreams | null = null;
  private pending: Pending[] = [];
  private buffer = "";
  private stderrTail = "";
  private nextId = 1;
  private crashesInARow = 0;

  private readonly cfg: ServerConfig;

  constructor(cfg: ServerConfig) {
    this.cfg = cfg;
  }

  call(tool: string, input: unknown, signal?: AbortSignal): Promise<CallResult> {
    if (signal?.aborted) {
      return Promise.resolve({ kind: "interrupted", started: false, reason: "aborted before start" });
    }
    if (this.crashesInARow >= this.cfg.restartLimit) {
      return Promise.resolve({
        kind: "unavailable",
        reason: "tool server restart limit reached: " + this.stderrTail.slice(-400),
      });
    }
    const child = this.ensureChild();
    const id = String(this.nextId++);
    return new Promise((resolve) => {
      const onAbort = () => this.abortAll("aborted");
      const settle = (r: CallResult) => {
        signal?.removeEventListener("abort", onAbort);
        resolve(r);
      };
      signal?.addEventListener("abort", onAbort, { once: true });
      this.pending.push({ id, settle });
      const payload = input && typeof input === "object" ? input : {};
      child.stdin.write(JSON.stringify({ id, tool, input: payload }) + "\n");
    });
  }

  shutdown(): void {
    this.abortAll("session shutdown");
  }

  private ensureChild(): ChildProcessWithoutNullStreams {
    if (this.child) return this.child;
    const child = this.cfg.spawner(
      ["-m", "switchbay.pi_tool_server", "--workspace", this.cfg.workspace],
      this.cfg.workspace,
    );
    child.stdout.setEncoding("utf8");
    child.stderr.setEncoding("utf8");
    child.stdout.on("data", (chunk: string) => this.onStdout(chunk));
    child.stderr.on("data", (chunk: string) => {
      this.stderrTail = (this.stderrTail + chunk).slice(-MAX_STDERR);
    });
    // A write to a dead child surfaces here; the exit handler settles calls.
    child.stdin.on("error", () => undefined);
    child.on("error", (err) => this.onExit(child, "spawn failed: " + err.message));
    child.on("exit", (code, sig) => this.onExit(child, "tool server exited (" + (sig ?? code) + ")"));
    this.child = child;
    return child;
  }

  private onStdout(chunk: string): void {
    this.buffer += chunk;
    let nl = this.buffer.indexOf("\n");
    while (nl >= 0) {
      const line = this.buffer.slice(0, nl).trim();
      this.buffer = this.buffer.slice(nl + 1);
      if (line) this.onLine(line);
      nl = this.buffer.indexOf("\n");
    }
  }

  private onLine(line: string): void {
    let msg: { id?: unknown; outcome?: unknown; result?: unknown; error?: unknown };
    try {
      msg = JSON.parse(line);
    } catch {
      this.stderrTail = (this.stderrTail + "\nbad protocol line: " + line.slice(0, 200)).slice(-MAX_STDERR);
      return;
    }
    const head = this.pending[0];
    if (!head || msg.id !== head.id) return;
    this.pending.shift();
    this.crashesInARow = 0;
    head.settle({
      kind: "answered",
      outcome: (typeof msg.outcome === "string" ? msg.outcome : "crashed") as Outcome,
      result: msg.result,
      error: typeof msg.error === "string" ? msg.error : "",
    });
  }

  private onExit(child: ChildProcessWithoutNullStreams, reason: string): void {
    if (this.child !== child) return;
    this.child = null;
    this.buffer = "";
    if (this.pending.length > 0) this.crashesInARow += 1;
    this.settleAll(reason + this.stderrSuffix());
  }

  private abortAll(reason: string): void {
    const child = this.child;
    this.child = null;
    this.buffer = "";
    this.settleAll(reason);
    if (child) killGroup(child, this.cfg.killGraceMs);
  }

  private settleAll(reason: string): void {
    const all = this.pending;
    this.pending = [];
    all.forEach((p, i) => p.settle({ kind: "interrupted", started: i === 0, reason }));
  }

  private stderrSuffix(): string {
    const tail = this.stderrTail.trim().slice(-400);
    return tail ? ": " + tail : "";
  }
}

/** Text the model sees for one call. Only the tool's own result, not an echo of the request. */
export function renderResult(r: CallResult): { text: string; isError: boolean } {
  switch (r.kind) {
    case "answered": {
      if (r.outcome === "skipped") {
        // An earlier attempt of this run already made the call; the
        // server sends the recorded result instead of running it again.
        const res = r.result as { text?: unknown } | null;
        return { text: typeof res?.text === "string" ? res.text : JSON.stringify(r.result ?? null), isError: false };
      }
      const body = r.outcome === "ok" || r.outcome === "tool_error"
        ? JSON.stringify(r.result ?? null)
        : r.error;
      return { text: r.outcome === "ok" ? body : r.outcome + ": " + (body || r.error), isError: r.outcome !== "ok" };
    }
    case "interrupted":
      return {
        text: (r.started ? "interrupted, may have partially run: " : "interrupted, not started: ") + r.reason,
        isError: true,
      };
    case "unavailable":
      return { text: "tool server unavailable: " + r.reason, isError: true };
  }
}

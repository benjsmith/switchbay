/**
 * Workspace switch coordination: paint the destination immediately,
 * serialize switch POSTs so the daemon cannot apply them out of order,
 * ignore stale hellos, and revert if the daemon rejects the change.
 */

export type SwitchResult =
  | { ok: true; seq: number; stale?: false }
  | { ok: false; seq: number; stale: true }
  | { ok: false; seq: number; stale?: false; error: string };

export type SwitchState =
  | { kind: "idle" }
  | {
      kind: "switching";
      path: string;
      previous: string | null;
      seq: number;
      deadline: number;
      httpDone: boolean;
    }
  | { kind: "hydrating"; path: string; seq: number; deadline: number };

type Listener = (path: string, seq: number) => void;
type FailListener = (path: string, previous: string | null, error: string, seq: number) => void;

const PENDING_MS = 10_000;

let seq = 0;
let lastHelloSeq = 0;
let lastBootId = "";
// Fresh per page load. sessionStorage survives reloads and tab
// duplication while seq restarts at 0, which wedges the next switch.
const clientId = (() => {
  try {
    return crypto.randomUUID();
  } catch {
    return `tab-${Math.random().toString(16).slice(2)}`;
  }
})();

export function workspaceSwitchClientId(): string {
  return clientId;
}
let state: SwitchState = { kind: "idle" };
let inflight: Promise<void> | null = null;
let queued: { path: string; current: string | null; fetchFn: typeof fetch; seq: number } | null = null;
const waiters = new Map<number, { resolve: (result: SwitchResult) => void }>();
const switchingListeners = new Set<Listener>();
const failListeners = new Set<FailListener>();

export function workspaceKey(path?: string | null): string {
  return (path || "").replace(/\/+$/, "");
}

export function sameWorkspacePath(a?: string | null, b?: string | null): boolean {
  const ka = workspaceKey(a);
  const kb = workspaceKey(b);
  return ka.length > 0 && ka === kb;
}

export function workspaceSwitchSeq(): number {
  return seq;
}

export function workspaceSwitchState(): SwitchState {
  expirePending();
  return state;
}

export function pendingWorkspacePath(): string | null {
  expirePending();
  return state.kind === "idle" ? null : state.path;
}

export function onWorkspaceSwitching(fn: Listener): () => void {
  switchingListeners.add(fn);
  return () => { switchingListeners.delete(fn); };
}

export function onWorkspaceSwitchFailed(fn: FailListener): () => void {
  failListeners.add(fn);
  return () => { failListeners.delete(fn); };
}

function expirePending(): void {
  if (state.kind === "idle") return;
  if (Date.now() <= state.deadline) return;
  state = { kind: "idle" };
}

export function beginWorkspaceSwitch(path: string, current: string | null): number {
  seq += 1;
  state = {
    kind: "switching",
    path,
    previous: current,
    seq,
    deadline: Date.now() + PENDING_MS,
    httpDone: false,
  };
  for (const fn of switchingListeners) fn(path, seq);
  return seq;
}

export function settleWorkspaceSwitch(workspace: string, hydrating?: boolean): void {
  expirePending();
  if (state.kind === "idle") return;
  if (!sameWorkspacePath(state.path, workspace)) return;
  if (hydrating) {
    state = {
      kind: "hydrating",
      path: state.path,
      seq: state.seq,
      deadline: Date.now() + PENDING_MS,
    };
    return;
  }
  state = { kind: "idle" };
}

export function noteDaemonBoot(bootId?: string | null): void {
  const next = String(bootId || "");
  if (!next || next === lastBootId) return;
  lastBootId = next;
  lastHelloSeq = 0;
}

export function helloMatchesPendingSwitch(
  workspace: string,
  switchSeq?: number | null,
  bootId?: string | null,
): boolean {
  expirePending();
  noteDaemonBoot(bootId);
  if (typeof switchSeq === "number") {
    if (switchSeq < lastHelloSeq) return false;
    lastHelloSeq = Math.max(lastHelloSeq, switchSeq);
  }
  if (state.kind === "idle") return true;
  if (state.kind === "switching" && state.httpDone) {
    // The matching POST already succeeded; a later hello is authoritative
    // even if another client moved the daemon.
    return typeof switchSeq !== "number" || switchSeq >= lastHelloSeq;
  }
  return sameWorkspacePath(state.path, workspace);
}

function failCurrent(path: string, mySeq: number, error: string): SwitchResult {
  if (mySeq !== seq) return { ok: false, seq: mySeq, stale: true };
  const revertTo = state.kind === "idle" ? null : state.kind === "switching" ? state.previous : null;
  state = { kind: "idle" };
  for (const fn of failListeners) fn(path, revertTo, error, mySeq);
  return { ok: false, seq: mySeq, error };
}

async function postSwitch(
  path: string,
  mySeq: number,
  fetchFn: typeof fetch,
): Promise<SwitchResult> {
  try {
    const r = await fetchFn("/api/workspaces/switch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path, seq: mySeq, client_id: clientId }),
    });
    if (mySeq !== seq) return { ok: false, seq: mySeq, stale: true };
    if (r.status === 409) {
      return failCurrent(path, mySeq, "stale switch");
    }
    if (!r.ok) {
      const body = await r.json().catch(() => ({} as { error?: string }));
      return failCurrent(path, mySeq, body.error ?? `HTTP ${r.status}`);
    }
    if (state.kind === "switching" && state.seq === mySeq) {
      state = { ...state, httpDone: true, deadline: Date.now() + PENDING_MS };
    }
    return { ok: true, seq: mySeq };
  } catch (e) {
    return failCurrent(path, mySeq, (e as Error).message);
  }
}

async function drainQueue(): Promise<void> {
  while (queued) {
    const job = queued;
    queued = null;
    const result = await postSwitch(job.path, job.seq, job.fetchFn);
    waiters.get(job.seq)?.resolve(result);
    waiters.delete(job.seq);
  }
  inflight = null;
}

export async function switchWorkspace(
  path: string,
  opts: {
    current?: string | null;
    fetchFn?: typeof fetch;
  } = {},
): Promise<SwitchResult> {
  const current = opts.current ?? (state.kind === "switching" ? state.previous : null);
  const mySeq = beginWorkspaceSwitch(path, current ?? null);
  const fetchFn = opts.fetchFn ?? fetch;
  const pending = new Promise<SwitchResult>((resolve) => {
    waiters.set(mySeq, { resolve });
  });
  if (queued) {
    waiters.get(queued.seq)?.resolve({ ok: false, seq: queued.seq, stale: true });
    waiters.delete(queued.seq);
  }
  queued = { path, current: current ?? null, fetchFn, seq: mySeq };
  if (!inflight) inflight = drainQueue();
  return pending;
}

/** Test helper: reset module state between cases. */
export function resetWorkspaceSwitchForTests(): void {
  seq = 0;
  lastHelloSeq = 0;
  lastBootId = "";
  state = { kind: "idle" };
  inflight = null;
  queued = null;
  waiters.clear();
  switchingListeners.clear();
  failListeners.clear();
}

/**
 * Workspace switch coordination: paint the destination immediately,
 * ignore stale responses when the user switches again, and revert if
 * the daemon rejects the change.
 */

export type SwitchResult =
  | { ok: true; seq: number; stale?: false }
  | { ok: false; seq: number; stale: true }
  | { ok: false; seq: number; stale?: false; error: string };

type Listener = (path: string, seq: number) => void;
type FailListener = (path: string, previous: string | null, error: string, seq: number) => void;

let seq = 0;
let pendingPath: string | null = null;
let previousPath: string | null = null;
const switchingListeners = new Set<Listener>();
const failListeners = new Set<FailListener>();

export function workspaceSwitchSeq(): number {
  return seq;
}

export function pendingWorkspacePath(): string | null {
  return pendingPath;
}

export function onWorkspaceSwitching(fn: Listener): () => void {
  switchingListeners.add(fn);
  return () => { switchingListeners.delete(fn); };
}

export function onWorkspaceSwitchFailed(fn: FailListener): () => void {
  failListeners.add(fn);
  return () => { failListeners.delete(fn); };
}

export function beginWorkspaceSwitch(path: string, current: string | null): number {
  seq += 1;
  previousPath = current;
  pendingPath = path;
  for (const fn of switchingListeners) fn(path, seq);
  return seq;
}

export function settleWorkspaceSwitch(workspace: string, hydrating?: boolean): void {
  if (!pendingPath) return;
  if (pendingPath !== workspace) return;
  if (hydrating) return;
  pendingPath = null;
  previousPath = null;
}

export function helloMatchesPendingSwitch(workspace: string): boolean {
  return pendingPath === null || pendingPath === workspace;
}

export async function switchWorkspace(
  path: string,
  opts: {
    current?: string | null;
    fetchFn?: typeof fetch;
  } = {},
): Promise<SwitchResult> {
  const current = opts.current ?? previousPath;
  const mySeq = beginWorkspaceSwitch(path, current ?? null);
  const f = opts.fetchFn ?? fetch;
  try {
    const r = await f("/api/workspaces/switch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path }),
    });
    if (mySeq !== seq) return { ok: false, seq: mySeq, stale: true };
    if (!r.ok) {
      const body = await r.json().catch(() => ({} as { error?: string }));
      const error = body.error ?? `HTTP ${r.status}`;
      const revertTo = previousPath;
      pendingPath = null;
      previousPath = null;
      for (const fn of failListeners) fn(path, revertTo, error, mySeq);
      return { ok: false, seq: mySeq, error };
    }
    return { ok: true, seq: mySeq };
  } catch (e) {
    if (mySeq !== seq) return { ok: false, seq: mySeq, stale: true };
    const error = (e as Error).message;
    const revertTo = previousPath;
    pendingPath = null;
    previousPath = null;
    for (const fn of failListeners) fn(path, revertTo, error, mySeq);
    return { ok: false, seq: mySeq, error };
  }
}

/** Test helper: reset module state between cases. */
export function resetWorkspaceSwitchForTests(): void {
  seq = 0;
  pendingPath = null;
  previousPath = null;
  switchingListeners.clear();
  failListeners.clear();
}

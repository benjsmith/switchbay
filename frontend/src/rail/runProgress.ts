/** In-thread live progress strip: snapshot reducer, elapsed clock, steer badges. */

export const RUN_PROGRESS_STATES = [
  "running",
  "steering",
  "stopped",
  "done",
  "failed",
] as const;

export type RunProgressStateName = (typeof RUN_PROGRESS_STATES)[number];

export type RunProgressSnap = {
  type?: "run_progress";
  thread_id: string;
  run_id: string;
  state: RunProgressStateName;
  step: string;
  started_at: string;
  files_touched: string[];
  files_touched_count?: number;
  tool_calls: number;
  ended_at?: string;
  elapsed_s?: number;
};

export type SteerDelivery = "queued" | "delivered" | "not_delivered";

export type SteerMsg = {
  id: string;
  thread_id: string;
  run_id: string;
  text: string;
  status: SteerDelivery;
};

export type StripState = {
  threadId: string | null;
  snap: RunProgressSnap | null;
  steers: SteerMsg[];
  filesOpen: boolean;
};

export type StripAction =
  | { type: "hydrate"; threadId: string | null; snap: RunProgressSnap | null; steers?: SteerMsg[] }
  | { type: "progress"; snap: RunProgressSnap }
  | { type: "steer"; steer: SteerMsg }
  | { type: "toggle_files" }
  | { type: "clear" };

export const EMPTY_STRIP: StripState = {
  threadId: null,
  snap: null,
  steers: [],
  filesOpen: false,
};

export function isProgressState(value: unknown): value is RunProgressStateName {
  return typeof value === "string"
    && (RUN_PROGRESS_STATES as readonly string[]).includes(value);
}

export function isActiveState(state: RunProgressStateName | null | undefined): boolean {
  return state === "running" || state === "steering";
}

export function parseProgress(raw: unknown): RunProgressSnap | null {
  if (!raw || typeof raw !== "object") return null;
  const o = raw as Record<string, unknown>;
  if (!isProgressState(o.state)) return null;
  const thread_id = String(o.thread_id ?? "");
  const run_id = String(o.run_id ?? "");
  if (!thread_id || !run_id) return null;
  const files = Array.isArray(o.files_touched)
    ? o.files_touched.map((p) => String(p)).filter(Boolean)
    : [];
  const count = typeof o.files_touched_count === "number"
    ? o.files_touched_count
    : files.length;
  return {
    type: "run_progress",
    thread_id,
    run_id,
    state: o.state,
    step: String(o.step ?? ""),
    started_at: String(o.started_at ?? ""),
    files_touched: files,
    files_touched_count: count,
    tool_calls: Number(o.tool_calls) || 0,
    ended_at: o.ended_at != null ? String(o.ended_at) : undefined,
    elapsed_s: typeof o.elapsed_s === "number" ? o.elapsed_s : undefined,
  };
}

export function parseSteer(raw: unknown): SteerMsg | null {
  if (!raw || typeof raw !== "object") return null;
  const o = raw as Record<string, unknown>;
  const id = String(o.id ?? "");
  const text = String(o.text ?? "");
  const thread_id = String(o.thread_id ?? "");
  const run_id = String(o.run_id ?? "");
  const status = o.status === "delivered" || o.status === "not_delivered" || o.status === "queued"
    ? o.status
    : null;
  if (!id || !text || !thread_id || !run_id || !status) return null;
  return { id, thread_id, run_id, text, status };
}

export function steerBadge(status: SteerDelivery): string {
  if (status === "delivered") return "Delivered";
  if (status === "not_delivered") return "Not delivered";
  return "Queued for next step";
}

export type ControlResult =
  | { ok: true }
  | { ok: false; error: string };

export type SteerResult =
  | { ok: true; id: string; run_id: string; thread_id: string; text: string }
  | { ok: false; error: string };

export function parseControlError(status: number, body: unknown, fallback: string): string {
  if (body && typeof body === "object" && "error" in body) {
    const err = (body as { error?: unknown }).error;
    if (typeof err === "string" && err.trim()) return err;
  }
  return `${fallback} (${status})`;
}

export function shouldApplyToThread(
  focusedThread: string | null,
  originatingThread: string,
): boolean {
  return !!focusedThread && focusedThread === originatingThread;
}

export function isNewerSnap(current: RunProgressSnap | null, incoming: RunProgressSnap): boolean {
  if (!current) return true;
  if (current.run_id === incoming.run_id) {
    if (!isActiveState(current.state) && isActiveState(incoming.state)) return false;
    return true;
  }
  const curStart = Date.parse(current.started_at);
  const nextStart = Date.parse(incoming.started_at);
  if (Number.isFinite(curStart) && Number.isFinite(nextStart) && nextStart < curStart) {
    return false;
  }
  if (isActiveState(current.state) && !isActiveState(incoming.state) && current.run_id !== incoming.run_id) {
    return false;
  }
  return true;
}

export function mergeHydrateSnap(
  current: RunProgressSnap | null,
  hydrated: RunProgressSnap | null,
): RunProgressSnap | null {
  if (!hydrated) return current;
  if (!current) return hydrated;
  if (current.run_id === hydrated.run_id) {
    // Prefer a terminal hydrated snapshot over a stale live WS state.
    if (!isActiveState(hydrated.state)) return hydrated;
    if (!isActiveState(current.state) && isActiveState(hydrated.state)) return current;
    return hydrated;
  }
  return isNewerSnap(current, hydrated) ? hydrated : current;
}

export function formatElapsed(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) {
    return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }
  return `${m}:${String(s).padStart(2, "0")}`;
}

export function elapsedMs(
  snap: RunProgressSnap,
  nowMs: number,
): number {
  const start = Date.parse(snap.started_at);
  if (!Number.isFinite(start)) return 0;
  if (!isActiveState(snap.state)) {
    if (typeof snap.elapsed_s === "number") return Math.max(0, snap.elapsed_s * 1000);
    if (snap.ended_at) {
      const end = Date.parse(snap.ended_at);
      if (Number.isFinite(end)) return Math.max(0, end - start);
    }
  }
  return Math.max(0, nowMs - start);
}

export function filesTouchedCount(snap: RunProgressSnap): number {
  if (typeof snap.files_touched_count === "number") return snap.files_touched_count;
  return snap.files_touched.length;
}

function upsertSteer(list: SteerMsg[], next: SteerMsg): SteerMsg[] {
  const i = list.findIndex((s) => s.id === next.id);
  if (i < 0) return [...list, next];
  const copy = list.slice();
  // Delivery only moves forward: queued → delivered | not_delivered.
  const prev = copy[i]!;
  const locked = prev.status === "delivered" || prev.status === "not_delivered";
  copy[i] = {
    ...prev,
    ...next,
    status: locked ? prev.status : next.status,
  };
  return copy;
}

export function reduceStrip(state: StripState, action: StripAction): StripState {
  switch (action.type) {
    case "clear":
      return { ...EMPTY_STRIP };
    case "hydrate": {
      const incoming = action.snap && action.threadId && action.snap.thread_id === action.threadId
        ? action.snap
        : null;
      const snap = mergeHydrateSnap(
        state.threadId === action.threadId ? state.snap : null,
        incoming,
      );
      const steers = (action.steers ?? []).filter(
        (s) => !action.threadId || s.thread_id === action.threadId,
      );
      return {
        threadId: action.threadId,
        snap,
        steers,
        filesOpen: false,
      };
    }
    case "progress": {
      if (state.threadId && action.snap.thread_id !== state.threadId) return state;
      if (!isNewerSnap(state.snap, action.snap)) return state;
      return {
        ...state,
        threadId: state.threadId ?? action.snap.thread_id,
        snap: action.snap,
      };
    }
    case "steer": {
      if (state.threadId && action.steer.thread_id !== state.threadId) return state;
      return {
        ...state,
        threadId: state.threadId ?? action.steer.thread_id,
        steers: upsertSteer(state.steers, action.steer),
      };
    }
    case "toggle_files":
      return { ...state, filesOpen: !state.filesOpen };
    default:
      return state;
  }
}

export function stripVisible(snap: RunProgressSnap | null): boolean {
  return snap != null;
}

export type FetchLike = (
  input: string,
  init?: { method?: string; headers?: Record<string, string>; body?: string },
) => Promise<{ ok: boolean; status: number; json: () => Promise<unknown> }>;

export async function requestStop(
  fetchFn: FetchLike,
  threadId: string | null,
): Promise<ControlResult> {
  if (!threadId) return { ok: false, error: "no thread focused" };
  try {
    const r = await fetchFn(`/api/threads/${encodeURIComponent(threadId)}/stop`, { method: "POST" });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) return { ok: false, error: parseControlError(r.status, body, "Stop failed") };
    return { ok: true };
  } catch (e) {
    return { ok: false, error: (e as Error).message || "Stop failed" };
  }
}

export type SteerApply = {
  result: ControlResult;
  steer?: SteerMsg;
  apply: boolean;
};

export async function requestSteer(
  fetchFn: FetchLike,
  threadId: string | null,
  text: string,
  focusedThread: string | null,
  runId = "",
): Promise<SteerApply> {
  if (!threadId) return { result: { ok: false, error: "no thread focused" }, apply: false };
  try {
    const r = await fetchFn(`/api/threads/${encodeURIComponent(threadId)}/steer`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    const body = await r.json().catch(() => ({})) as {
      id?: string; run_id?: string; text?: string; error?: string;
    };
    if (!r.ok) {
      return { result: { ok: false, error: parseControlError(r.status, body, "Steer failed") }, apply: false };
    }
    if (!body.id) return { result: { ok: false, error: "Steer failed" }, apply: false };
    const steer: SteerMsg = {
      id: body.id,
      thread_id: threadId,
      run_id: String(body.run_id ?? runId),
      text: String(body.text ?? text),
      status: "queued",
    };
    return {
      result: { ok: true },
      steer,
      apply: shouldApplyToThread(focusedThread, threadId),
    };
  } catch (e) {
    return { result: { ok: false, error: (e as Error).message || "Steer failed" }, apply: false };
  }
}

export function draftAfterSteer(result: ControlResult, draft: string): string {
  return result.ok ? "" : draft;
}

export function followUpComposerText(text: string): string {
  return text;
}

/**
 * Spoken conversation helpers. The dictation mic does not use this.
 *
 * A live call sends one utterance at a time. If the thread is already
 * streaming, the next utterance waits: the daemon allows one run per
 * thread, and a second send would be rejected while browser use or
 * computer use is still going.
 */

export const SILENCE_MS = 650;

/** Body for POST /api/voice/session. Never includes a provider key. */
export function sessionRequestBody(
  active: boolean,
  threadId: string | null,
  workspace?: string | null,
): { active: boolean; thread_id?: string; workspace?: string } {
  const body: { active: boolean; thread_id?: string; workspace?: string } = { active };
  if (threadId) body.thread_id = threadId;
  if (workspace) body.workspace = workspace;
  return body;
}

/** Chat message for one spoken line, aimed at the thread the call started on. */
export function utteranceMessage(
  text: string,
  threadId: string | null,
  opts: { n?: number; preference?: number } = {},
): {
  type: "user_input";
  text: string;
  thread_id?: string;
  n?: number;
  preference?: number;
} {
  const msg: {
    type: "user_input";
    text: string;
    thread_id?: string;
    n?: number;
    preference?: number;
  } = { type: "user_input", text };
  if (threadId) msg.thread_id = threadId;
  if (opts.n && opts.n >= 2) msg.n = opts.n;
  if (typeof opts.preference === "number") msg.preference = opts.preference;
  return msg;
}

/**
 * Spoken reply for one handed-off task. Text is collected only after
 * the task is actually sent, and only for the run that task started.
 * A run already in progress does not count.
 */
export type ReplyTrack = {
  pending: boolean;
  runId: string | null;
  text: string;
};

export function replyTrack(): ReplyTrack {
  return { pending: false, runId: null, text: "" };
}

export function markHandoffSent(track: ReplyTrack): ReplyTrack {
  void track;
  return { pending: true, runId: null, text: "" };
}

export function bindReplyRun(
  track: ReplyTrack,
  runId: string,
  threadId: string,
  pinned: string | null,
): ReplyTrack {
  if (!track.pending || track.runId) return track;
  if (pinned && threadId !== pinned) return track;
  return { ...track, runId };
}

export function appendReply(track: ReplyTrack, runId: string, delta: string): ReplyTrack {
  if (!track.runId || track.runId !== runId || !delta) return track;
  return { ...track, text: track.text + delta };
}

export function finishReply(
  track: ReplyTrack,
  runId: string,
): { track: ReplyTrack; text: string | null } {
  if (!track.pending || !track.runId || track.runId !== runId) {
    return { track, text: null };
  }
  const text = speakableText(track.text);
  return { track: replyTrack(), text: text || null };
}

export type BusyRun = {
  is_background?: boolean;
  provider?: string;
  thread_id?: string;
  status?: string;
};

const BUSY = new Set(["running", "planning", "merging"]);

export function threadIsBusy(runs: BusyRun[], threadId: string | null): boolean {
  if (!threadId) return false;
  return runs.some((run) =>
    !run.is_background
    && run.provider !== "pty"
    && run.thread_id === threadId
    && (!run.status || BUSY.has(run.status)),
  );
}

/** Finished sentences to speak now, and the unfinished tail. */
export function splitSpeakable(buffer: string): { ready: string[]; rest: string } {
  const ready: string[] = [];
  const pattern = /[.!?]+(?:\s+|$)/g;
  let last = 0;
  for (const match of buffer.matchAll(pattern)) {
    const end = (match.index ?? 0) + match[0].length;
    const piece = buffer.slice(last, end).trim();
    if (piece) ready.push(piece);
    last = end;
  }
  return { ready, rest: buffer.slice(last) };
}

/** Strip markup that should not be read aloud. */
export function speakableText(raw: string): string {
  return raw
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/`[^`]+`/g, " ")
    .replace(/[*_#>[\]()]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export function utteranceReady(opts: {
  finalText: string;
  interim: string;
  lastResultAt: number;
  now: number;
  silenceMs?: number;
}): string | null {
  if (opts.interim.trim()) return null;
  const text = opts.finalText.trim();
  if (!text) return null;
  const wait = opts.silenceMs ?? SILENCE_MS;
  if (opts.now - opts.lastResultAt < wait) return null;
  return text;
}

/**
 * One outgoing line. While the thread is busy, later lines join the
 * one that is waiting so nothing the person said is dropped.
 */
export function nextUtterance(
  held: string | null,
  incoming: string | null,
  busy: boolean,
): { send: string | null; held: string | null } {
  const text = (incoming ?? "").trim();
  if (busy) {
    const merged = [held, text].filter(Boolean).join(" ").trim();
    return { send: null, held: merged || null };
  }
  const send = [held, text].filter(Boolean).join(" ").trim();
  return { send: send || null, held: null };
}

export function downsampleTo24k(input: Float32Array, inputRate: number): Int16Array {
  const rate = inputRate > 0 ? inputRate : 24000;
  const ratio = rate / 24000;
  const outLen = Math.max(1, Math.floor(input.length / ratio));
  const out = new Int16Array(outLen);
  for (let i = 0; i < outLen; i++) {
    const src = Math.min(input.length - 1, Math.floor(i * ratio));
    const sample = Math.max(-1, Math.min(1, input[src] ?? 0));
    out[i] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
  }
  return out;
}

export function pcm16ToBase64(pcm: Int16Array): string {
  const bytes = new Uint8Array(pcm.buffer, pcm.byteOffset, pcm.byteLength);
  let binary = "";
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) {
    binary += String.fromCharCode(...bytes.subarray(i, i + step));
  }
  return btoa(binary);
}

export function pcm16Base64ToFloat(encoded: string): Float32Array {
  const binary = atob(encoded);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  const view = new DataView(bytes.buffer);
  const samples = Math.floor(bytes.length / 2);
  const out = new Float32Array(samples);
  for (let i = 0; i < samples; i++) {
    out[i] = view.getInt16(i * 2, true) / 0x8000;
  }
  return out;
}

type Sink = (delta: string, ended: boolean) => void;
let sink: Sink | null = null;

export type RunNote = {
  kind: "start" | "delta" | "end";
  runId: string;
  threadId?: string;
  delta?: string;
};

type RunListener = (note: RunNote) => void;
let runListener: RunListener | null = null;

/** The chat stream calls this for runs, including ones off the focused thread. */
export function noteVoiceRun(note: RunNote): void {
  runListener?.(note);
}

export function setRunListener(next: RunListener | null): void {
  runListener = next;
}

/** The chat stream calls this on every token. No listener, no work. */
export function noteAssistantDelta(delta: string): void {
  if (sink && delta) sink(delta, false);
}

export function noteAssistantSegmentEnd(): void {
  if (sink) sink("", true);
}

export function setAssistantSink(next: Sink | null): void {
  sink = next;
}

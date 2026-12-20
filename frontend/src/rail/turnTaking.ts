/** Adaptive end-of-turn and barge-in routing. Mirrors the daemon rules. */

export const COMPLETE_SILENCE_MS = 1100;
export const INCOMPLETE_SILENCE_MS = 2300;
export const BARGE_IN_MS = 300;

const TRAIL = /(?:\b(?:and|so|but|because|if|or|to|with|um|uh|er|ah|like|the|a|an|of|for|in|on|at)\b|[,:;]|[.]{3}|…|-|—)$/i;
const STOP = /^\s*(?:stop|never mind|nevermind|cancel|scratch that|hold on[, ]+forget that|wait[, ]+instead\b.*|actually do\b.*)\s*[.!]?\s*$/i;
const ADD = /^\s*(?:also\b|by the way\b|and after that\b|one more thing\b)/i;

export function looksIncomplete(text: string): boolean {
  const line = (text || "").trim();
  if (!line) return true;
  if (/[.!?]$/.test(line)) return false;
  return TRAIL.test(line);
}

export function silenceWindowMs(
  text: string,
  completeMs = COMPLETE_SILENCE_MS,
  incompleteMs = INCOMPLETE_SILENCE_MS,
): number {
  return looksIncomplete(text) ? incompleteMs : completeMs;
}

export function utteranceReady(opts: {
  text: string;
  lastVoiceAt: number;
  now: number;
  completeMs?: number;
  incompleteMs?: number;
  instant?: boolean;
}): string | null {
  const line = (opts.text || "").trim();
  if (!line) return null;
  if (opts.instant) return line;
  const wait = silenceWindowMs(line, opts.completeMs, opts.incompleteMs);
  if (opts.now - opts.lastVoiceAt < wait) return null;
  return line;
}

export type BargeIntent = "stop" | "additive" | "ambiguous";
export type BargeAction = "pivot" | "queue";

export function bargeIntent(text: string): BargeIntent {
  const line = (text || "").trim();
  if (!line) return "ambiguous";
  if (STOP.test(line)) return "stop";
  if (ADD.test(line)) return "additive";
  return "ambiguous";
}

export function routeBargeIn(
  text: string,
  override?: "pivot" | "resume" | null,
): BargeAction {
  if (override === "pivot") return "pivot";
  if (override === "resume") return "queue";
  return bargeIntent(text) === "stop" ? "pivot" : "queue";
}

export class BargeInMachine {
  bargeMs: number;
  speaking = false;
  paused = false;
  speechMs = 0;
  queuedTts: string[] = [];
  queuedTurn: string | null = null;

  constructor(bargeMs = BARGE_IN_MS) {
    this.bargeMs = bargeMs;
  }

  startSpeaking(sentences: string[]): void {
    this.speaking = true;
    this.paused = false;
    this.speechMs = 0;
    this.queuedTts = [...sentences];
    this.queuedTurn = null;
  }

  noteVad(speech: boolean, frameMs: number): boolean {
    if (!this.speaking || this.paused) {
      this.speechMs = 0;
      return false;
    }
    if (speech) {
      this.speechMs += frameMs;
      if (this.speechMs >= this.bargeMs) {
        this.paused = true;
        this.speaking = false;
        return true;
      }
      return false;
    }
    this.speechMs = 0;
    return false;
  }

  commit(text: string, override?: "pivot" | "resume" | null): {
    action: BargeAction;
    send: string;
    resumeTts: string[];
  } {
    const action = routeBargeIn(text, override);
    const line = (text || "").trim();
    if (action === "pivot") {
      this.queuedTts = [];
      this.queuedTurn = null;
      this.paused = false;
      return { action, send: line, resumeTts: [] };
    }
    this.queuedTurn = line || null;
    const resumeTts = [...this.queuedTts];
    this.paused = false;
    this.speaking = resumeTts.length > 0;
    return { action, send: line, resumeTts };
  }

  playback_finished(): void {
    this.speaking = false;
    this.paused = false;
    this.queuedTts = [];
    this.speechMs = 0;
  }
}

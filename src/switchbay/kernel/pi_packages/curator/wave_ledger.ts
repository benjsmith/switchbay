/**
 * Per-session ledger for the Pi pack: tool-call budget, repeat calls,
 * and result size.
 *
 * On the L1 CURATE task Pi on grok-4.7 spent its calls exploring and
 * re-reading, and its prompt grew to about 115k tokens a turn before it
 * wrote anything. The ledger does three things in the tool wrapper:
 *   - answers an identical repeat of a read-only call with a pointer to
 *     the earlier result instead of the same text again;
 *   - caps the text of one result so a single lint or listing call
 *     cannot add tens of thousands of tokens to every later turn;
 *   - ends each result with the budget used and, in a CURATE wave, a
 *     nudge to write, commit and finish as the budget runs down.
 *
 * Run tests: node --experimental-strip-types --test src/switchbay/kernel/pi_packages/curator/wave_ledger.test.ts
 */
import type { CallResult } from "./tool_server.ts";

// Calls with no side effects. Their answers only change after a write.
export const READ_TOOLS: ReadonlySet<string> = new Set([
  "search_wiki", "read_wiki_page", "list_wiki_pages", "load_skill", "read_source",
  "ce_query", "ce_graph_retrieve", "ce_epoch_summary", "ce_lint", "ce_planner",
  "read_workspace_plan", "list_threads",
]);

// Full text matters for these: the model edits what it read.
const UNCAPPED: ReadonlySet<string> = new Set(["read_wiki_page", "read_source"]);

export type LedgerConfig = {
  maxToolCalls: number;
  maxResultChars: number;
};

export type Admission =
  | { kind: "run"; call: number }
  | { kind: "repeat"; call: number; first: number };

type Phase = "exploring" | "written" | "committed" | "finished";

function key(tool: string, input: unknown): string {
  return tool + " " + canonical(input);
}

/** JSON with sorted keys, so {a,b} and {b,a} are the same call. */
export function canonical(value: unknown): string {
  if (Array.isArray(value)) return "[" + value.map(canonical).join(",") + "]";
  if (value && typeof value === "object") {
    const obj = value as Record<string, unknown>;
    return "{" + Object.keys(obj).sort()
      .filter((k) => obj[k] !== undefined)
      .map((k) => JSON.stringify(k) + ":" + canonical(obj[k])).join(",") + "}";
  }
  return JSON.stringify(value ?? null);
}

function answeredOk(r: CallResult): Record<string, unknown> | null {
  if (r.kind !== "answered" || r.outcome !== "ok") return null;
  return r.result && typeof r.result === "object" ? (r.result as Record<string, unknown>) : {};
}

export class WaveLedger {
  private calls = 0;
  private wave = false;
  private phase: Phase = "exploring";
  private seen = new Map<string, number>();
  private readonly cfg: LedgerConfig;

  constructor(cfg: LedgerConfig) {
    this.cfg = cfg;
  }

  /** Count the call; say whether it needs to run. */
  admit(tool: string, input: unknown): Admission {
    this.calls += 1;
    if (!READ_TOOLS.has(tool)) {
      return { kind: "run", call: this.calls };
    }
    const first = this.seen.get(key(tool, input));
    return first === undefined
      ? { kind: "run", call: this.calls }
      : { kind: "repeat", call: this.calls, first };
  }

  /** Note what a finished call changed. */
  record(tool: string, input: unknown, call: number, r: CallResult): void {
    if (READ_TOOLS.has(tool)) {
      if (r.kind === "answered" && r.outcome === "ok") this.seen.set(key(tool, input), call);
      return;
    }
    // Anything else may have changed the wiki, so earlier reads are stale.
    this.seen.clear();
    const ok = answeredOk(r);
    if (tool === "ce_wave_prime") this.wave = true;
    if (!ok) return;
    if (tool === "ce_score_diff" || tool === "propose_wiki_page" || tool === "propose_page_edit") {
      if (ok.ok !== false && ok.accepted !== false && this.phase === "exploring") this.phase = "written";
    } else if (tool === "ce_wiki_commit" && ok.committed === true) {
      this.phase = "committed";
    } else if (tool === "ce_wave_finish" && ok.committed === true) {
      this.phase = "finished";
    }
  }

  repeatText(a: Extract<Admission, { kind: "repeat" }>): string {
    return "repeat of call #" + a.first + " with the same input; nothing has been written since, " +
      "so that result still holds. Use it instead of calling again.";
  }

  /** Cap one result's text. */
  shape(tool: string, text: string): string {
    const max = this.cfg.maxResultChars;
    if (UNCAPPED.has(tool) || text.length <= max) return text;
    return text.slice(0, max) + "\n[truncated " + (text.length - max) +
      " chars; narrow the call (a type, a limit, a section) if you need the rest]";
  }

  /** Budget line, plus a nudge when a CURATE wave is behind its budget. */
  footer(): string {
    const max = this.cfg.maxToolCalls;
    const line = "[budget: tool call " + this.calls + " of " + max + "]";
    const nudge = this.wave ? this.nudge(this.calls / max) : "";
    return nudge ? line + " " + nudge : line;
  }

  private nudge(used: number): string {
    switch (this.phase) {
      case "finished":
        return "";
      case "committed":
        return "Committed. Call ce_wave_finish, then report.";
      case "written":
        return used >= 0.6 ? "Page written. Now ce_scrub_check, ce_wiki_commit, then ce_wave_finish." : "";
      case "exploring":
        if (used >= 0.8) return "Budget nearly spent and nothing written. Write one page with ce_score_diff now, then commit.";
        return used >= 0.4 ? "No page written yet. Stop exploring: pick one page and write it with ce_score_diff." : "";
    }
  }
}

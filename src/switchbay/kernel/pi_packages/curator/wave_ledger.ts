/**
 * Per-session ledger for the Pi pack: tool-call budget, the read cap,
 * repeat calls, and result size.
 *
 * On the L1 CURATE task Pi on grok-4.7 spent its calls exploring and
 * re-reading, and its prompt grew to about 70k tokens a turn before it
 * wrote anything. Measured on two v0.27.0 runs: 48 calls, then the first
 * write at call 49, in both. The ledger acts on that in the tool wrapper:
 *   - in a CURATE wave, refuses evidence reads once READ_CAP of them have
 *     run and no page has been written, with a message that says what to do;
 *   - nudges at call FIRST_NUDGE_AT and again, bluntly, at BLUNT_NUDGE_AT
 *     while nothing is written;
 *   - after a write, tells the model to scrub and commit that page before
 *     it writes another, and to call ce_wave_finish after the commit;
 *   - answers an identical repeat of a read-only call with a pointer to
 *     the earlier result;
 *   - caps the text of one result so a single lint or listing call cannot
 *     add tens of thousands of tokens to every later turn;
 *   - ends each result with the budget used;
 *   - outside a CURATE wave, while the run has only read, nudges on the
 *     first footer whose call count is at least QA_NUDGE_AT, and again on
 *     the first footer that reaches each further 10 calls, toward find_wiki_pages, which
 *     lists every page with a property in one call. A BioCure question
 *     that asked for such a list took 107 calls with search_wiki and
 *     read_wiki_page.
 *
 * Run tests: node --experimental-strip-types --test src/switchbay/kernel/pi_packages/curator/wave_ledger.test.ts
 */
import type { CallResult } from "./tool_server.ts";

// Calls with no side effects. Their answers only change after a write.
export const READ_TOOLS: ReadonlySet<string> = new Set([
  "search_wiki", "find_wiki_pages", "read_wiki_page", "list_wiki_pages", "load_skill", "read_source",
  "ce_query", "ce_graph_retrieve", "ce_epoch_summary", "ce_lint", "ce_planner",
  "read_workspace_plan", "list_threads",
]);

// Reads that gather evidence for the page. Wave setup (load_skill, ce_sweep,
// list_wiki_pages, ce_epoch_summary, ce_lint) is not counted: it is the
// protocol, and in both measured runs it took 10 calls.
export const EVIDENCE_TOOLS: ReadonlySet<string> = new Set([
  "read_wiki_page", "search_wiki", "find_wiki_pages", "read_source", "ce_query", "ce_graph_retrieve", "ce_run",
]);

// naming.py picks the title and stem of the page about to be written.
const EXEMPT_SCRIPTS: ReadonlySet<string> = new Set(["naming.py", "naming"]);

// Full text matters for these: the model edits what it read.
const UNCAPPED: ReadonlySet<string> = new Set(["read_wiki_page", "read_source"]);

const WRITE_TOOLS: ReadonlySet<string> = new Set(["ce_score_diff", "propose_wiki_page", "propose_page_edit"]);

export const READ_CAP = 10;
export const FIRST_NUDGE_AT = 15;
export const BLUNT_NUDGE_AT = 25;
export const QA_NUDGE_AT = 40;
export const QA_NUDGE_EVERY = 10;

export type LedgerConfig = {
  maxToolCalls: number;
  maxResultChars: number;
  maxReadsBeforeWrite: number;
  firstNudgeAt: number;
  bluntNudgeAt: number;
  qaNudgeAt: number;
  /** Whether the node has find_wiki_pages, so the nudge may name it. */
  propertySearch: boolean;
};

/** Thresholds from the call budget; a small budget pulls them in. */
export function ledgerConfig(maxToolCalls: number, maxResultChars: number, propertySearch = true): LedgerConfig {
  return {
    maxToolCalls,
    maxResultChars,
    maxReadsBeforeWrite: READ_CAP,
    firstNudgeAt: Math.min(FIRST_NUDGE_AT, Math.ceil(maxToolCalls * 0.4)),
    bluntNudgeAt: Math.min(BLUNT_NUDGE_AT, Math.ceil(maxToolCalls * 0.6)),
    qaNudgeAt: Math.min(QA_NUDGE_AT, Math.ceil(maxToolCalls * 0.4)),
    propertySearch,
  };
}

export type Admission =
  | { kind: "run"; call: number }
  | { kind: "repeat"; call: number; first: number }
  | { kind: "refused"; call: number; text: string };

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

/** ce_score_diff reports accept and applied; the propose tools report ok. */
function writeLanded(tool: string, ok: Record<string, unknown>): boolean {
  if (tool === "ce_score_diff") return ok.accept === true && ok.applied !== false;
  return ok.ok !== false;
}

function pageOf(input: unknown): string {
  const o = (input && typeof input === "object" ? input : {}) as Record<string, unknown>;
  const name = o.page ?? o.path ?? o.title;
  return typeof name === "string" && name ? name : "(unnamed page)";
}

function isExempt(tool: string, input: unknown): boolean {
  if (tool !== "ce_run") return false;
  const script = (input && typeof input === "object" ? (input as Record<string, unknown>).script : "");
  return typeof script === "string" && EXEMPT_SCRIPTS.has(script.trim());
}

export class WaveLedger {
  private calls = 0;
  private wave = false;
  private reads = 0;
  private written = false;
  private committed = false;
  private finished = false;
  private produced = false;
  // Highest question-answering threshold already announced; 0 for none.
  private qaNudged = 0;
  private uncommitted = new Set<string>();
  private seen = new Map<string, number>();
  private readonly cfg: LedgerConfig;

  constructor(cfg: LedgerConfig) {
    this.cfg = cfg;
  }

  /** Count the call; say whether it runs, is a repeat, or is refused. */
  admit(tool: string, input: unknown): Admission {
    this.calls += 1;
    if (READ_TOOLS.has(tool)) {
      const first = this.seen.get(key(tool, input));
      if (first !== undefined) return { kind: "repeat", call: this.calls, first };
    }
    if (this.countsAsRead(tool, input)) {
      if (this.reads >= this.cfg.maxReadsBeforeWrite) {
        return { kind: "refused", call: this.calls, text: this.refusal() };
      }
      this.reads += 1;
    }
    return { kind: "run", call: this.calls };
  }

  /** Note what a finished call changed. */
  record(tool: string, input: unknown, call: number, r: CallResult): void {
    if (READ_TOOLS.has(tool)) {
      if (r.kind === "answered" && r.outcome === "ok") this.seen.set(key(tool, input), call);
      return;
    }
    // Anything else may have changed the wiki, so earlier reads are stale.
    this.seen.clear();
    if (tool === "ce_wave_prime") this.wave = true;
    const ok = answeredOk(r);
    if (!ok) return;
    this.produced = true;
    if (WRITE_TOOLS.has(tool) && writeLanded(tool, ok)) {
      this.written = true;
      this.uncommitted.add(pageOf(input));
    } else if (tool === "ce_wiki_commit" && ok.committed === true) {
      this.committed = true;
      this.uncommitted.clear();
    } else if (tool === "ce_wave_finish" && ok.committed === true) {
      this.finished = true;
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

  /** Budget line, plus the nudge for where the wave stands. */
  footer(): string {
    const line = "[budget: tool call " + this.calls + " of " + this.cfg.maxToolCalls + "]";
    const nudge = this.wave ? this.nudge() : this.qaNudge();
    return nudge ? line + " " + nudge : line;
  }

  /** Question answering: reads only so far, and a lot of them. */
  private qaNudge(): string {
    const { qaNudgeAt } = this.cfg;
    if (this.produced || this.calls < qaNudgeAt) return "";
    // Calls made together in one turn can carry the count past a threshold
    // (2, 49, 64, 76 was seen), so a threshold counts as reached from the
    // first footer at or above it, and is announced once.
    const reached = qaNudgeAt + Math.floor((this.calls - qaNudgeAt) / QA_NUDGE_EVERY) * QA_NUDGE_EVERY;
    if (reached <= this.qaNudged) return "";
    this.qaNudged = reached;
    const lead = "Call " + this.calls + " and still reading. ";
    if (!this.cfg.propertySearch) {
      return lead + "If you can answer from what you have read, answer now and say what you could not check.";
    }
    return lead + "If the answer is every page with some property (an office, a type, a status), " +
      "call find_wiki_pages with where and text: one call gives the total and the matching pages, " +
      "which is cheaper than reading pages one by one. For a count, read total. Then answer.";
  }

  private countsAsRead(tool: string, input: unknown): boolean {
    return this.wave && !this.written && EVIDENCE_TOOLS.has(tool) && !isExempt(tool, input);
  }

  private readsLeft(): number {
    return Math.max(0, this.cfg.maxReadsBeforeWrite - this.reads);
  }

  private refusal(): string {
    return "read cap reached: " + this.cfg.maxReadsBeforeWrite + " evidence reads and no page written, so this call did not run. " +
      "Write one page now with ce_score_diff (new_page true for a new page); the gate says what citations it still needs. " +
      "Reads open again once a page is written.";
  }

  private nudge(): string {
    if (this.finished) return "";
    if (this.uncommitted.size > 1) {
      return this.uncommitted.size + " pages are written but not committed. Run ce_scrub_check on each, then " +
        "ce_wiki_commit, before you write another page.";
    }
    if (this.uncommitted.size === 1) {
      return "Page written. Next: ce_scrub_check, then ce_wiki_commit, then ce_wave_finish. " +
        "Write another page only after this one is committed.";
    }
    if (this.committed) return "Committed. Call ce_wave_finish, then report.";
    const left = "reads left before the cap: " + this.readsLeft();
    if (this.calls >= this.cfg.bluntNudgeAt) {
      return "Call " + this.calls + " and nothing written (" + left + "). Write one page with ce_score_diff now, then commit.";
    }
    if (this.calls >= this.cfg.firstNudgeAt) {
      return "No page written yet (" + left + "). Stop exploring: pick one page and write it with ce_score_diff.";
    }
    return "";
  }
}

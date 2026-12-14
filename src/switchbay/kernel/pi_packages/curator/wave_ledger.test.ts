// Node tests for the Pi pack's per-session ledger.
// Run: node --experimental-strip-types --test src/switchbay/kernel/pi_packages/curator/wave_ledger.test.ts
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { WaveLedger, canonical, ledgerConfig, READ_CAP, QA_NUDGE_AT } from "./wave_ledger.ts";
import type { CallResult } from "./tool_server.ts";

const ok = (result: unknown = {}): CallResult => ({ kind: "answered", outcome: "ok", result, error: "" });
const failed = (result: unknown): CallResult => ({ kind: "answered", outcome: "tool_error", result, error: "" });
const accepted = ok({ accept: true, applied: true });
const rejected = ok({ accept: false, reason: "no citations" });
const committed = ok({ ok: true, committed: true });

function ledger(maxToolCalls = 120) {
  return new WaveLedger(ledgerConfig(maxToolCalls, 50));
}

// Runs one call through the ledger the way index.ts does and returns the
// footer the model would see, tagged with how the call was admitted.
function call(l: WaveLedger, tool: string, input: unknown, r: CallResult = ok()): string {
  const a = l.admit(tool, input);
  if (a.kind === "repeat") return "REPEAT #" + a.first + " " + l.footer();
  if (a.kind === "refused") return "REFUSED " + a.text + " " + l.footer();
  l.record(tool, input, a.call, r);
  return l.footer();
}

function primed(maxToolCalls = 120) {
  const l = ledger(maxToolCalls);
  call(l, "ce_wave_prime", {});
  return l;
}

const read = (l: WaveLedger, i: number | string) => call(l, "read_wiki_page", { page: "p" + i });

test("canonical ignores key order and undefined fields", () => {
  assert.equal(canonical({ b: 1, a: [1, { d: 2, c: undefined }] }), canonical({ a: [1, { d: 2 }], b: 1 }));
  assert.notEqual(canonical({ a: 1 }), canonical({ a: "1" }));
});

test("an identical read is answered with a pointer until something writes", () => {
  const l = ledger();
  call(l, "read_wiki_page", { page: "a" });
  assert.match(call(l, "read_wiki_page", { page: "a" }), /^REPEAT #1 /);
  assert.doesNotMatch(read(l, "b"), /REPEAT/);
  call(l, "ce_score_diff", { page: "a", new_text: "y" }, accepted);
  assert.doesNotMatch(call(l, "read_wiki_page", { page: "a" }), /REPEAT/);
});

test("failed reads are not cached and non-read tools never repeat", () => {
  const l = ledger();
  call(l, "search_wiki", { query: "q" }, failed({ ok: false }));
  assert.doesNotMatch(call(l, "search_wiki", { query: "q" }), /REPEAT/);
  call(l, "ce_run", { script: "s.py" });
  assert.doesNotMatch(call(l, "ce_run", { script: "s.py" }), /REPEAT/);
});

test("long results are capped except page and source reads", () => {
  const l = new WaveLedger(ledgerConfig(100, 10));
  const long = "x".repeat(40);
  assert.match(l.shape("ce_lint", long), /^x{10}\n\[truncated 30 chars/);
  assert.equal(l.shape("read_wiki_page", long), long);
  assert.equal(l.shape("ce_lint", "short"), "short");
});

test("budget line counts every call, repeats included", () => {
  const l = ledger(10);
  call(l, "list_wiki_pages", {});
  assert.equal(call(l, "list_wiki_pages", {}), "REPEAT #1 [budget: tool call 2 of 10]");
});

test("outside a CURATE wave there are no curate nudges and no read cap, and nothing is said before call 40", () => {
  const l = ledger();
  for (let i = 0; i < 39; i++) assert.doesNotMatch(read(l, i), /REFUSED|nothing written|No page/);
  assert.equal(l.footer(), "[budget: tool call 39 of 120]");
});

test("thresholds follow the budget but never exceed 15, 25 and 10", () => {
  assert.deepEqual(ledgerConfig(120, 1), { maxToolCalls: 120, maxResultChars: 1, maxReadsBeforeWrite: READ_CAP, firstNudgeAt: 15, bluntNudgeAt: 25, qaNudgeAt: QA_NUDGE_AT, propertySearch: true });
  const small = ledgerConfig(20, 1);
  assert.equal(small.firstNudgeAt, 8);
  assert.equal(small.bluntNudgeAt, 12);
  assert.equal(small.qaNudgeAt, 8);
});

test("nudges land at call 15 and call 25 while nothing is written", () => {
  const l = primed();
  const footers: string[] = [];
  for (let i = 2; i <= 26; i++) footers.push(call(l, "list_wiki_pages", { type: "t" + i }));
  assert.doesNotMatch(footers[12], /nothing|No page/);          // call 14
  assert.match(footers[13], /call 15 of 120\] No page written yet \(reads left before the cap: 10\)/);
  assert.match(footers[22], /call 24 of 120\] No page written yet/);
  assert.match(footers[23], /call 25 of 120\] Call 25 and nothing written/);
});

test("the eleventh evidence read is refused with a message that says what to do", () => {
  const l = primed();
  for (let i = 1; i <= 10; i++) assert.doesNotMatch(read(l, i), /REFUSED/);
  const out = read(l, 11);
  assert.match(out, /^REFUSED read cap reached: 10 evidence reads and no page written/);
  assert.match(out, /ce_score_diff \(new_page true for a new page\)/);
  assert.match(out, /Reads open again once a page is written/);
  assert.match(out, /call 12 of 120\]/);
  assert.match(call(l, "ce_query", { verb: "introspect" }), /REFUSED/);
});

test("setup calls, repeats and naming.py do not use up the read cap", () => {
  const l = primed();
  for (const t of ["load_skill", "ce_sweep", "list_wiki_pages", "ce_epoch_summary", "ce_lint", "ce_planner"]) {
    call(l, t, { n: t });
  }
  for (let i = 1; i <= 9; i++) read(l, i);
  assert.match(read(l, 1), /^REPEAT/);
  call(l, "ce_run", { script: "naming.py", args: "recommend-analysis wiki" });
  call(l, "ce_run", { script: "naming.py", args: "x" });
  assert.doesNotMatch(read(l, 10), /REFUSED/);
  assert.match(read(l, 11), /REFUSED/);
});

test("the cap opens once a page is written, not when the gate rejects one", () => {
  const l = primed();
  for (let i = 1; i <= 10; i++) read(l, i);
  call(l, "ce_score_diff", { page: "wiki/a.md" }, rejected);
  assert.match(read(l, 11), /REFUSED/);
  call(l, "ce_score_diff", { page: "wiki/a.md" }, accepted);
  assert.doesNotMatch(read(l, 12), /REFUSED/);
});

test("one page at a time: write, then commit, then the next", () => {
  const l = primed();
  assert.match(call(l, "ce_score_diff", { page: "wiki/a.md" }, accepted), /Page written\. Next: ce_scrub_check, then ce_wiki_commit, then ce_wave_finish\. Write another page only after this one is committed/);
  assert.match(call(l, "ce_score_diff", { page: "wiki/b.md" }, accepted), /2 pages are written but not committed\. Run ce_scrub_check on each, then ce_wiki_commit, before you write another page/);
  assert.match(call(l, "ce_wiki_commit", { message: "m" }, ok({ ok: true, committed: false })), /2 pages are written/);
  assert.match(call(l, "ce_wiki_commit", { message: "m" }, committed), /Committed\. Call ce_wave_finish, then report/);
  assert.match(call(l, "ce_score_diff", { page: "wiki/c.md" }, accepted), /^\[budget: tool call 6 of 120\] Page written/);
  call(l, "ce_wiki_commit", { message: "m2" }, committed);
  assert.equal(call(l, "ce_wave_finish", {}, ok({ ok: true, committed: true })), "[budget: tool call 8 of 120]");
});

test("rewriting the same page twice counts as one uncommitted page", () => {
  const l = primed();
  call(l, "ce_score_diff", { page: "wiki/a.md" }, accepted);
  assert.match(call(l, "ce_score_diff", { page: "wiki/a.md" }, accepted), /Page written\. Next/);
});

// Replay of the real call sequences from the two v0.27.0 L1 runs
// (switchbay-cases 825c774, calls.jsonl; inputs shortened). Pi on grok-4.7
// explored for 48 calls and wrote at call 49 in both. Replayed through the
// ledger, the model would have seen the first nudge on call 15 and been
// refused its eleventh evidence read on call 21. A refused call is counted
// and the sequence is replayed as recorded, so calls after 21 show what the
// cap would have turned away rather than what the model would then have done.
type Replay = { firstNudge: number; bluntNudge: number; firstRefused: number; refusedBeforeWrite: number; firstWrite: number };

function replay(run: string): Replay {
  const calls: Array<[string, Record<string, unknown>]> = JSON.parse(
    readFileSync(new URL("./l1_v027_calls.json", import.meta.url), "utf8"),
  )[run];
  const l = ledger();
  const seen: Replay = { firstNudge: 0, bluntNudge: 0, firstRefused: 0, refusedBeforeWrite: 0, firstWrite: 0 };
  calls.forEach(([tool, input], i) => {
    const n = i + 1;
    const result = tool === "ce_score_diff" ? accepted : tool === "ce_wiki_commit" ? committed
      : tool === "ce_wave_finish" ? committed : ok();
    const out = call(l, tool, input, result);
    if (!seen.firstNudge && /No page written yet/.test(out)) seen.firstNudge = n;
    if (!seen.bluntNudge && /and nothing written/.test(out)) seen.bluntNudge = n;
    if (out.startsWith("REFUSED")) {
      seen.firstRefused ||= n;
      if (!seen.firstWrite) seen.refusedBeforeWrite += 1;
    }
    if (!seen.firstWrite && tool === "ce_score_diff") seen.firstWrite = n;
  });
  return seen;
}

test("replay of L1 run 1 (committed in the real run)", () => {
  assert.deepEqual(replay("L1-r1"), { firstNudge: 15, bluntNudge: 25, firstRefused: 21, refusedBeforeWrite: 22, firstWrite: 49 });
});

test("replay of L1 run 2 (cut off at the cap in the real run)", () => {
  assert.deepEqual(replay("L1-r2"), { firstNudge: 15, bluntNudge: 25, firstRefused: 21, refusedBeforeWrite: 26, firstWrite: 49 });
});

// Question answering: no wave, and nothing but reads.
const ask = (l: WaveLedger, i: number, tool = "search_wiki") => call(l, tool, { query: "q" + i });

test("a question-answering run is nudged toward property search at call 40 and every 10 calls after", () => {
  const l = ledger();
  const footers: string[] = [];
  for (let i = 1; i <= 60; i++) footers.push(ask(l, i));
  for (const n of [1, 15, 25, 39, 41, 49, 51, 59]) assert.doesNotMatch(footers[n - 1], /find_wiki_pages/, "call " + n);
  assert.match(footers[39], /^\[budget: tool call 40 of 120\] Call 40 and still reading\./);
  assert.match(footers[39], /find_wiki_pages with where and text/);
  assert.match(footers[39], /For a count, read total/);
  assert.match(footers[49], /call 50 of 120\] Call 50 and still reading/);
  assert.match(footers[59], /call 60 of 120\] Call 60 and still reading/);
});

test("the question-answering nudge never fires on the curate-wave counts or reads cap", () => {
  const l = primed();
  const footers: string[] = [];
  for (let i = 2; i <= 45; i++) footers.push(call(l, "list_wiki_pages", { type: "t" + i }));
  assert.ok(footers.every((f) => !/still reading|find_wiki_pages/.test(f)));
  assert.match(footers[39], /Call 41 and nothing written/);
  assert.match(footers[12], /call 14 of 120\]$/);
  assert.match(footers[13], /No page written yet/);
});

test("a run that has produced something is not nudged to stop reading", () => {
  const l = ledger();
  for (let i = 1; i <= 10; i++) ask(l, i);
  call(l, "create_report", { title: "r" });
  for (let i = 12; i <= 50; i++) assert.doesNotMatch(ask(l, i), /still reading/);
  const failedOnly = ledger();
  call(failedOnly, "save_plot", { name: "p" }, failed({ ok: false }));
  for (let i = 2; i <= 39; i++) ask(failedOnly, i);
  assert.match(ask(failedOnly, 40), /Call 40 and still reading/);
});

test("the nudge names find_wiki_pages only when the node has it", () => {
  const l = new WaveLedger(ledgerConfig(120, 50, false));
  for (let i = 1; i < 40; i++) ask(l, i);
  const text = ask(l, 40);
  assert.match(text, /Call 40 and still reading\. If you can answer from what you have read, answer now/);
  assert.doesNotMatch(text, /find_wiki_pages/);
});

test("a small call budget pulls the question-answering nudge in", () => {
  const l = ledger(20);
  const footers: string[] = [];
  for (let i = 1; i <= 9; i++) footers.push(ask(l, i));
  assert.doesNotMatch(footers[6], /still reading/);
  assert.match(footers[7], /call 8 of 20\] Call 8 and still reading/);
});

test("find_wiki_pages is a read: a repeat gets a pointer and a curate wave counts it as evidence", () => {
  const l = ledger();
  call(l, "find_wiki_pages", { where: { office: "x" } });
  assert.match(call(l, "find_wiki_pages", { where: { office: "x" } }), /^REPEAT #1/);
  const w = primed();
  for (let i = 1; i <= READ_CAP; i++) call(w, "find_wiki_pages", { text: "t" + i });
  assert.match(call(w, "find_wiki_pages", { text: "t11" }), /^REFUSED read cap reached/);
});

// Calls made together in one turn: the count moves by more than one between
// the footers the model reads. Here the footer is read only at the given counts.
function footersAt(l: WaveLedger, counts: number[]): string[] {
  const out: string[] = [];
  let done = 0;
  for (const target of counts) {
    while (done < target) {
      done += 1;
      const a = l.admit("search_wiki", { query: "b" + done });
      l.record("search_wiki", { query: "b" + done }, a.call, ok());
    }
    out.push(l.footer());
  }
  return out;
}

test("batched counts 2, 49, 64, 76 are nudged at the first footer past each threshold, once per threshold", () => {
  const f = footersAt(ledger(), [2, 49, 64, 76]);
  assert.doesNotMatch(f[0], /still reading/);
  assert.match(f[1], /call 49 of 120\] Call 49 and still reading/);
  assert.match(f[2], /call 64 of 120\] Call 64 and still reading/);
  assert.match(f[3], /call 76 of 120\] Call 76 and still reading/);
});

test("a threshold is announced once, and a later footer in the same band says nothing", () => {
  const f = footersAt(ledger(), [39, 41, 45, 49, 50, 52, 59, 60, 60, 71]);
  const nudged = f.map((x) => /still reading/.test(x));
  assert.deepEqual(nudged, [false, true, false, false, true, false, false, true, false, true]);
});

test("a run that produced something is not nudged when its count jumps past a threshold", () => {
  const l = ledger();
  call(l, "create_report", { title: "r" });
  for (const f of footersAt(l, [49, 64, 76])) assert.doesNotMatch(f, /still reading/);
});

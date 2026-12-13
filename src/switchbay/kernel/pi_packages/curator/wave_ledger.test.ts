// Node tests for the Pi pack's per-session ledger.
// Run: node --experimental-strip-types --test src/switchbay/kernel/pi_packages/curator/wave_ledger.test.ts
import { test } from "node:test";
import assert from "node:assert/strict";
import { WaveLedger, canonical } from "./wave_ledger.ts";
import type { CallResult } from "./tool_server.ts";

const ok = (result: unknown): CallResult => ({ kind: "answered", outcome: "ok", result, error: "" });
const failed = (result: unknown): CallResult => ({ kind: "answered", outcome: "tool_error", result, error: "" });

function ledger(maxToolCalls = 100, maxResultChars = 50) {
  return new WaveLedger({ maxToolCalls, maxResultChars });
}

// Runs one call through the ledger the way index.ts does and returns
// the text the model would see, or "REPEAT" for a pointer answer.
function call(l: WaveLedger, tool: string, input: unknown, r: CallResult): string {
  const a = l.admit(tool, input);
  if (a.kind === "repeat") return "REPEAT #" + a.first + " " + l.footer();
  l.record(tool, input, a.call, r);
  return l.footer();
}

test("canonical ignores key order and undefined fields", () => {
  assert.equal(canonical({ b: 1, a: [1, { d: 2, c: undefined }] }), canonical({ a: [1, { d: 2 }], b: 1 }));
  assert.notEqual(canonical({ a: 1 }), canonical({ a: "1" }));
});

test("an identical read is answered with a pointer until something writes", () => {
  const l = ledger();
  call(l, "read_wiki_page", { page: "a" }, ok({ content: "x" }));
  assert.match(call(l, "read_wiki_page", { page: "a" }, ok({})), /^REPEAT #1 /);
  assert.doesNotMatch(call(l, "read_wiki_page", { page: "b" }, ok({})), /REPEAT/);
  call(l, "ce_score_diff", { page: "a", new_text: "y" }, ok({ ok: true }));
  assert.doesNotMatch(call(l, "read_wiki_page", { page: "a" }, ok({})), /REPEAT/);
});

test("failed reads are not cached and non-read tools never repeat", () => {
  const l = ledger();
  call(l, "search_wiki", { query: "q" }, failed({ ok: false }));
  assert.doesNotMatch(call(l, "search_wiki", { query: "q" }, ok({})), /REPEAT/);
  call(l, "ce_run", { script: "s.py" }, ok({}));
  assert.doesNotMatch(call(l, "ce_run", { script: "s.py" }, ok({})), /REPEAT/);
});

test("long results are capped except page and source reads", () => {
  const l = ledger(100, 10);
  const long = "x".repeat(40);
  assert.match(l.shape("ce_lint", long), /^x{10}\n\[truncated 30 chars/);
  assert.equal(l.shape("read_wiki_page", long), long);
  assert.equal(l.shape("ce_lint", "short"), "short");
});

test("budget line counts every call, repeats included", () => {
  const l = ledger(10);
  call(l, "list_wiki_pages", {}, ok({}));
  assert.equal(call(l, "list_wiki_pages", {}, ok({})), "REPEAT #1 [budget: tool call 2 of 10]");
});

test("no nudges outside a CURATE wave", () => {
  const l = ledger(10);
  for (let i = 0; i < 9; i++) call(l, "search_wiki", { query: String(i) }, ok({}));
  assert.equal(l.footer(), "[budget: tool call 9 of 10]");
});

test("a wave is nudged to write, then commit, then finish", () => {
  const l = ledger(10);
  call(l, "ce_wave_prime", {}, ok({ ok: true, mode: "create" }));
  assert.doesNotMatch(call(l, "read_wiki_page", { page: "1" }, ok({})), /written/);
  assert.match(call(l, "read_wiki_page", { page: "2" }, ok({})), /\[budget: tool call 3 of 10\]$/);
  assert.match(call(l, "read_wiki_page", { page: "3" }, ok({})), /No page written yet/);
  assert.match(call(l, "ce_score_diff", { page: "p" }, ok({ ok: false })), /No page written yet/);
  assert.doesNotMatch(call(l, "ce_score_diff", { page: "p", t: 1 }, ok({ ok: true })), /No page/);
  assert.match(call(l, "ce_scrub_check", {}, ok({})), /ce_wiki_commit, then ce_wave_finish/);
  assert.match(call(l, "ce_wiki_commit", { message: "m" }, ok({ ok: true, committed: false })), /ce_scrub_check, ce_wiki_commit/);
  assert.match(call(l, "ce_wiki_commit", { message: "m" }, ok({ ok: true, committed: true })), /Committed\. Call ce_wave_finish/);
  assert.equal(call(l, "ce_wave_finish", {}, ok({ ok: true, committed: true })), "[budget: tool call 10 of 10]");
});

test("late in the budget with nothing written the nudge gets blunt", () => {
  const l = ledger(10);
  call(l, "ce_wave_prime", {}, ok({ ok: true }));
  for (let i = 0; i < 7; i++) call(l, "read_wiki_page", { page: String(i) }, ok({}));
  assert.match(l.footer(), /Budget nearly spent and nothing written/);
});

// Replay of the tool-name sequence from L1 run 2 (Pi on grok-4.7,
// 13 Dec 2026, first 60 calls), with the inputs it most likely used.
// Under the 120-call default budget the ledger starts nudging at call
// 48, and the repeated listings and page reads come back as pointers.
test("L1 run 2 replay: repeats become pointers and the write nudge arrives", () => {
  const l = ledger(120, 12000);
  const seq: Array<[string, unknown]> = [
    ["ce_wave_prime", {}], ["load_skill", { name: "curiosity-engine" }],
    ["load_skill", { name: "curiosity-engine", section: "CURATE" }],
    ["load_skill", { name: "curiosity-engine" }],
    ["ce_sweep", { verb: "concept-candidates" }], ["ce_epoch_summary", {}],
  ];
  for (const t of ["concept", "analysis", "entity", "fact", "evidence", "concept"]) {
    seq.push(["list_wiki_pages", { type: t }]);
  }
  for (let i = 0; i < 21; i++) seq.push(["read_wiki_page", { page: "wiki/p" + (i % 14) + ".md" }]);
  let repeats = 0;
  for (const [tool, input] of seq) {
    if (call(l, tool, input, ok({ ok: true })).startsWith("REPEAT")) repeats += 1;
  }
  // 1 load_skill + 1 listing + 7 page re-reads (no write in between).
  assert.equal(repeats, 9);
  while (!/No page written yet/.test(l.footer())) call(l, "ce_run", { script: "x.py" }, ok({}));
  assert.match(l.footer(), /tool call 48 of 120/);
});

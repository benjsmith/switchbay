import assert from "node:assert/strict";
import { test } from "node:test";
import {
  CODE_CONTENT_NOTE,
  DEFAULT_WIKI_SOURCES,
  githubPrToggleLocked,
  normalizeWikiSources,
  wikiSourcesPatch,
  WIKI_SOURCE_KEYS,
} from "./wikiSources.ts";

test("wiki source defaults keep the first four on and GitHub PR evidence off", () => {
  assert.deepEqual(DEFAULT_WIKI_SOURCES, {
    chat_insights: true,
    local_docs: true,
    stakeholders: true,
    design_decisions: true,
    github_pr_evidence: false,
  });
  assert.deepEqual([...WIKI_SOURCE_KEYS], [
    "chat_insights",
    "local_docs",
    "stakeholders",
    "design_decisions",
    "github_pr_evidence",
  ]);
});

test("normalizeWikiSources fills missing keys from the defaults", () => {
  assert.deepEqual(normalizeWikiSources({ github_pr_evidence: true }), {
    ...DEFAULT_WIKI_SOURCES,
    github_pr_evidence: true,
  });
  assert.deepEqual(normalizeWikiSources(null), DEFAULT_WIKI_SOURCES);
});

test("wikiSourcesPatch sends one boolean source key", () => {
  assert.deepEqual(wikiSourcesPatch("local_docs", false), {
    sources: { local_docs: false },
  });
});

test("GitHub PR toggle locks when enterprise policy refuses the fetch", () => {
  assert.equal(githubPrToggleLocked({ github_pr_fetch_allowed: false }), true);
  assert.equal(githubPrToggleLocked({ github_pr_fetch_allowed: true }), false);
  assert.equal(githubPrToggleLocked(undefined), false);
});

test("code content note states that code is linked by path and commit", () => {
  assert.match(CODE_CONTENT_NOTE, /never copied into the graph/);
  assert.match(CODE_CONTENT_NOTE, /file path and commit/);
});

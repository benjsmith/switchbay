import assert from "node:assert/strict";
import { test } from "node:test";
import {
  dropWikiHealthEntries,
  shouldFetchWikiHealthPending,
  wikiEnabled,
  wikiIsOff,
  wikiToggleBody,
} from "./wikiMode.ts";

test("plain workspace mode is wiki-off", () => {
  const mode = { workspace_kind: "plain", wiki: { enabled: false } };
  assert.equal(wikiEnabled(mode), false);
  assert.equal(wikiIsOff(mode), true);
  assert.equal(shouldFetchWikiHealthPending(mode), false);
});

test("wiki workspace mode keeps wiki health", () => {
  const mode = { workspace_kind: "wiki", wiki: { enabled: true } };
  assert.equal(wikiEnabled(mode), true);
  assert.equal(shouldFetchWikiHealthPending(mode), true);
});

test("wiki-off hello drops wiki_health rail cards", () => {
  const entries = [
    { source: "system", text: "connected" },
    { source: "wiki_health", text: "issues" },
  ];
  const kept = dropWikiHealthEntries(entries, {
    workspace_kind: "plain",
    wiki: { enabled: false },
  });
  assert.deepEqual(kept, [{ source: "system", text: "connected" }]);
});

test("wiki toggle body keeps a real boolean", () => {
  assert.deepEqual(wikiToggleBody(false), { enabled: false });
  assert.deepEqual(wikiToggleBody(true), { enabled: true });
  assert.equal(typeof wikiToggleBody(false).enabled, "boolean");
});

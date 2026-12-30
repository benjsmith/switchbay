import assert from "node:assert/strict";
import { test } from "node:test";
import { FULL_PRODUCT } from "./productTheme.ts";
import {
  definitionFrom,
  draftFrom,
  draftsEqual,
  tabShown,
} from "./productSettingsModel.ts";

test("shown Graph is one flag, not a hide checkbox plus Graph on", () => {
  const draft = draftFrom({
    ...FULL_PRODUCT,
    defaults: { graph: false },
    tabs: { hide: ["graph"] },
  });
  assert.equal(tabShown(draft, "graph"), false);
  const definition = definitionFrom({ ...draft, graph: true, hide_tabs: [] }, FULL_PRODUCT);
  assert.equal(definition.defaults.graph, true);
  assert.equal(definition.tabs.hide.includes("graph"), false);
});

test("hiding Graph writes both the tab hide and graph default", () => {
  const draft = draftFrom(FULL_PRODUCT);
  const definition = definitionFrom({ ...draft, graph: false }, FULL_PRODUCT);
  assert.equal(definition.defaults.graph, false);
  assert.equal(definition.tabs.hide.includes("graph"), true);
});

test("draftsEqual ignores hide-list order", () => {
  const a = draftFrom(FULL_PRODUCT);
  const b = { ...a, hide_tabs: ["table", "plot"], hide_desks: ["code"] };
  const c = { ...a, hide_tabs: ["plot", "table"], hide_desks: ["code"] };
  assert.equal(draftsEqual(b, c), true);
  assert.equal(draftsEqual(a, b), false);
});

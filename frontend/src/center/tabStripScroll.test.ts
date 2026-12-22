import assert from "node:assert/strict";
import { test } from "node:test";
import { nextTabStripScrollLeft } from "./tabStripScroll.ts";

test("active Overview pins the tab strip to the start so Graph stays visible", () => {
  assert.equal(nextTabStripScrollLeft({
    activeId: "overview",
    activeKind: "overview",
    scrollLeft: 84,
  }), 0);
});

test("other active tabs leave the current strip scroll alone", () => {
  assert.equal(nextTabStripScrollLeft({
    activeId: "graph",
    activeKind: "graph",
    scrollLeft: 84,
  }), 84);
});

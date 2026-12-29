import assert from "node:assert/strict";
import { test } from "node:test";
import { FULL_PRODUCT, graphAllowed, productColor } from "./productTheme.ts";

test("product colour follows the theme", () => {
  assert.equal(productColor({ light: "#2b6f9e", dark: "#7eb6dc" }, "light"), "#2b6f9e");
  assert.equal(productColor({ light: "#2b6f9e", dark: "#7eb6dc" }, "dark"), "#7eb6dc");
});

test("graph stays hidden when the profile turns it off", () => {
  assert.equal(graphAllowed({ ...FULL_PRODUCT, graph: false }, true), false);
  assert.equal(graphAllowed({ ...FULL_PRODUCT, defaults: { graph: false } }, true), false);
  assert.equal(graphAllowed(FULL_PRODUCT, true), true);
  assert.equal(graphAllowed(FULL_PRODUCT, false), false);
});

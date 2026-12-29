import assert from "node:assert/strict";
import { test } from "node:test";
import { classicViewBox, graphBoxReady } from "./classicGraphSize.ts";

test("a zero-size graph box is not ready for a classic viewBox", () => {
  assert.equal(graphBoxReady(0, 0), false);
  assert.equal(classicViewBox(0, 0), null);
  assert.equal(classicViewBox(0, 480), null);
});

test("a laid-out graph box produces the classic centred viewBox", () => {
  assert.equal(graphBoxReady(800, 600), true);
  assert.equal(classicViewBox(800, 600), "-400,-300,800,600");
});

import assert from "node:assert/strict";
import test from "node:test";
import { walkthroughMode } from "./walkthroughMode.ts";

test("walkthrough keeps Zen while the cockpit is locked", () => {
  assert.equal(walkthroughMode("power", true, "zen"), "zen");
  assert.equal(walkthroughMode("power", true, "power"), "zen");
  assert.equal(walkthroughMode("zen", true, "zen"), "zen");
});

test("walkthrough can open Power when the cockpit is unlocked", () => {
  assert.equal(walkthroughMode("power", false, "zen"), "power");
  assert.equal(walkthroughMode("zen", false, "power"), "zen");
});

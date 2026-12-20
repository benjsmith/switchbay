import assert from "node:assert/strict";
import { test } from "node:test";
import { MIC_CONSTRAINTS, pcm16ToFloat } from "./audioCapture.ts";

test("mic capture asks the browser for echo cancellation", () => {
  assert.equal(MIC_CONSTRAINTS.echoCancellation, true);
  assert.equal(MIC_CONSTRAINTS.noiseSuppression, true);
  assert.equal(MIC_CONSTRAINTS.autoGainControl, true);
  assert.equal(MIC_CONSTRAINTS.channelCount, 1);
});

test("24 kHz pcm16 frames decode to float samples", () => {
  const pcm = new Int16Array([0, 16384, -16384]);
  const floats = pcm16ToFloat(pcm.buffer);
  assert.equal(floats.length, 3);
  assert.ok(Math.abs(floats[1]! - 0.5) < 0.02);
  assert.ok(floats[2]! < 0);
});

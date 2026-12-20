import assert from "node:assert/strict";
import { test } from "node:test";
import {
  BargeInMachine,
  bargeIntent,
  looksIncomplete,
  routeBargeIn,
  silenceWindowMs,
  utteranceReady,
} from "./turnTaking.ts";

test("a finished clause uses the short commit window", () => {
  assert.equal(looksIncomplete("Open the invoice."), false);
  assert.equal(silenceWindowMs("Open the invoice."), 1100);
  assert.equal(utteranceReady({
    text: "Open the invoice.",
    lastVoiceAt: 1000,
    now: 2200,
  }), "Open the invoice.");
});

test("a trailing conjunction waits through the grace window", () => {
  assert.equal(looksIncomplete("check the form and"), true);
  assert.equal(silenceWindowMs("check the form and"), 2300);
  assert.equal(utteranceReady({
    text: "check the form and",
    lastVoiceAt: 1000,
    now: 2200,
  }), null);
  assert.equal(utteranceReady({
    text: "check the form and",
    lastVoiceAt: 1000,
    now: 3400,
  }), "check the form and");
});

test("fillers and a trailing comma stay incomplete", () => {
  assert.equal(looksIncomplete("um"), true);
  assert.equal(looksIncomplete("open the page,"), true);
  assert.equal(looksIncomplete("wait…"), true);
});

test("instant send commits without waiting", () => {
  assert.equal(utteranceReady({
    text: "send this now",
    lastVoiceAt: 1000,
    now: 1001,
    instant: true,
  }), "send this now");
});

test("barge-in stop cues pivot and additive cues queue", () => {
  assert.equal(bargeIntent("stop"), "stop");
  assert.equal(bargeIntent("never mind"), "stop");
  assert.equal(bargeIntent("scratch that"), "stop");
  assert.equal(bargeIntent("also check the total"), "additive");
  assert.equal(bargeIntent("by the way"), "additive");
  assert.equal(routeBargeIn("what time is it"), "queue");
  assert.equal(routeBargeIn("stop", "resume"), "queue");
  assert.equal(routeBargeIn("also this", "pivot"), "pivot");
});

test("sustained speech pauses playback and ambiguous speech queues", () => {
  const machine = new BargeInMachine();
  machine.startSpeaking(["Hello.", "More detail."]);
  assert.equal(machine.noteVad(true, 100), false);
  assert.equal(machine.noteVad(true, 100), false);
  assert.equal(machine.noteVad(true, 100), true);
  assert.equal(machine.paused, true);
  const routed = machine.commit("what about Tuesday");
  assert.equal(routed.action, "queue");
  assert.deepEqual(routed.resumeTts, ["Hello.", "More detail."]);
});

test("a stop cue discards remaining speech", () => {
  const machine = new BargeInMachine();
  machine.startSpeaking(["Hello.", "More detail."]);
  machine.noteVad(true, 300);
  const routed = machine.commit("cancel");
  assert.equal(routed.action, "pivot");
  assert.deepEqual(routed.resumeTts, []);
});

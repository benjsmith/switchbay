import assert from "node:assert/strict";
import { test } from "node:test";
import {
  appendReply,
  bindReplyRun,
  downsampleTo24k,
  finishReply,
  markHandoffSent,
  nextUtterance,
  pcm16Base64ToFloat,
  pcm16ToBase64,
  replyTrack,
  sessionRequestBody,
  speakableText,
  splitSpeakable,
  threadIsBusy,
  utteranceMessage,
  utteranceReady,
} from "./voiceTalk.ts";

test("a finished sentence is ready and the tail stays", () => {
  const split = splitSpeakable("Hello there. Still going");
  assert.deepEqual(split.ready, ["Hello there."]);
  assert.equal(split.rest, "Still going");
});

test("a fragment without a stop is not spoken yet", () => {
  const split = splitSpeakable("not yet");
  assert.deepEqual(split.ready, []);
  assert.equal(split.rest, "not yet");
});

test("markup is not read aloud", () => {
  assert.equal(speakableText("See `code` and **this**."), "See and this .");
});

test("silence after a final transcript commits it", () => {
  assert.equal(utteranceReady({
    finalText: "open the page",
    interim: "",
    lastResultAt: 1000,
    now: 1700,
  }), "open the page");
});

test("an interim result holds the commit", () => {
  assert.equal(utteranceReady({
    finalText: "open",
    interim: " the",
    lastResultAt: 1000,
    now: 5000,
  }), null);
});

test("a busy thread holds the line and a free thread sends it", () => {
  const held = nextUtterance(null, "check the form", true);
  assert.equal(held.send, null);
  assert.equal(held.held, "check the form");
  const more = nextUtterance(held.held, "and the total", true);
  assert.equal(more.held, "check the form and the total");
  const flushed = nextUtterance(more.held, null, false);
  assert.equal(flushed.send, "check the form and the total");
  assert.equal(flushed.held, null);
});

test("only this thread's streaming run counts as busy", () => {
  const runs = [
    { thread_id: "other", status: "running", provider: "grok-build" },
    { thread_id: "here", status: "running", provider: "pty" },
    { thread_id: "here", status: "running", is_background: true, provider: "grok-build" },
  ];
  assert.equal(threadIsBusy(runs, "here"), false);
  assert.equal(threadIsBusy([
    { thread_id: "here", status: "running", provider: "grok-build" },
  ], "here"), true);
  assert.equal(threadIsBusy(runs, null), false);
});

test("48 kHz audio is halved on the way to 24 kHz", () => {
  const input = new Float32Array([0.5, 0, -1, 0]);
  const pcm = downsampleTo24k(input, 48000);
  assert.equal(pcm.length, 2);
  assert.ok(pcm[0]! > 0);
  assert.ok(pcm[1]! < 0);
});

test("pcm16 survives a base64 round trip", () => {
  const pcm = new Int16Array([0, 16384, -16384, 32767]);
  const back = pcm16Base64ToFloat(pcm16ToBase64(pcm));
  assert.equal(back.length, 4);
  assert.ok(Math.abs(back[1]! - 0.5) < 0.02);
  assert.ok(back[2]! < 0);
});

test("the session request names the thread and carries no key", () => {
  const body = sessionRequestBody(true, "thread-a", "/home/me/ws");
  const blob = JSON.stringify(body);
  assert.deepEqual(body, { active: true, thread_id: "thread-a", workspace: "/home/me/ws" });
  assert.equal(blob.includes("XAI_API_KEY"), false);
  assert.equal(blob.includes("xai-"), false);
  assert.equal(JSON.stringify(sessionRequestBody(false, null)), "{\"active\":false}");
});

test("a spoken line stays on the thread the call started on", () => {
  const msg = utteranceMessage("check the form", "thread-a", { n: 0 });
  assert.equal(msg.thread_id, "thread-a");
  assert.equal(msg.text, "check the form");
  assert.equal("n" in msg, false);
});

test("a queued hand-off speaks the whole later reply", () => {
  let track = replyTrack();
  const early = finishReply(appendReply(track, "run-a", "still working"), "run-a");
  assert.equal(early.text, null);
  track = markHandoffSent(track);
  const ignored = finishReply(track, "run-a");
  assert.equal(ignored.text, null);
  assert.equal(ignored.track.pending, true);
  track = bindReplyRun(track, "run-b", "thread-a", "thread-a");
  track = bindReplyRun(track, "run-c", "thread-a", "thread-a");
  assert.equal(track.runId, "run-b");
  const long = "The invoice is paid. " + "detail ".repeat(80);
  track = appendReply(track, "run-b", "The invoice is paid. ");
  track = appendReply(track, "run-b", "detail ".repeat(80));
  const done = finishReply(track, "run-b");
  assert.ok(done.text);
  assert.ok(done.text!.length > 500);
  assert.equal(done.text!.startsWith("The invoice is paid."), true);
  assert.equal(done.text!.includes("detail"), true);
  assert.equal(done.track.pending, false);
  assert.equal(long.length > 500, true);
});

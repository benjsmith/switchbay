import assert from "node:assert/strict";
import { test } from "node:test";
import {
  EMPTY_STRIP,
  elapsedMs,
  filesTouchedCount,
  formatElapsed,
  isActiveState,
  parseProgress,
  parseSteer,
  reduceStrip,
  steerBadge,
  stripVisible,
  type RunProgressSnap,
  type SteerMsg,
} from "./runProgress.ts";

const snap = (over: Partial<RunProgressSnap> = {}): RunProgressSnap => ({
  thread_id: "th-1",
  run_id: "run-1",
  state: "running",
  step: "Adding snap detection to puzzle pieces",
  started_at: "2026-12-21T08:12:04Z",
  files_touched: ["game/src/snap.ts", "game/src/pieces.ts"],
  files_touched_count: 2,
  tool_calls: 41,
  ...over,
});

test("parseProgress accepts the live snapshot shape", () => {
  const parsed = parseProgress({
    type: "run_progress",
    thread_id: "th-1",
    run_id: "run-1",
    state: "running",
    step: "Adding snap detection to puzzle pieces",
    started_at: "2026-12-21T08:12:04Z",
    files_touched: ["game/src/snap.ts"],
    tool_calls: 41,
  });
  assert.ok(parsed);
  assert.equal(parsed?.tool_calls, 41);
  assert.equal(parsed?.files_touched[0], "game/src/snap.ts");
  assert.equal(parseProgress({ state: "paused" }), null);
});

test("strip reducer hydrates the focused thread and ignores others", () => {
  const hydrated = reduceStrip(EMPTY_STRIP, {
    type: "hydrate",
    threadId: "th-1",
    snap: snap(),
    steers: [],
  });
  assert.equal(hydrated.snap?.run_id, "run-1");
  const ignored = reduceStrip(hydrated, {
    type: "progress",
    snap: snap({ thread_id: "th-other", step: "nope" }),
  });
  assert.equal(ignored.snap?.step, "Adding snap detection to puzzle pieces");
  const updated = reduceStrip(hydrated, {
    type: "progress",
    snap: snap({ step: "Writing tests", tool_calls: 42 }),
  });
  assert.equal(updated.snap?.step, "Writing tests");
  assert.equal(updated.snap?.tool_calls, 42);
});

test("finished runs stay visible as a summary line", () => {
  const live = reduceStrip(EMPTY_STRIP, {
    type: "hydrate",
    threadId: "th-1",
    snap: snap(),
  });
  assert.equal(stripVisible(live.snap), true);
  const done = reduceStrip(live, {
    type: "progress",
    snap: snap({ state: "done", ended_at: "2026-12-21T08:14:04Z", elapsed_s: 120 }),
  });
  assert.equal(stripVisible(done.snap), true);
  assert.equal(isActiveState(done.snap?.state), false);
  const stopped = reduceStrip(live, {
    type: "progress",
    snap: snap({ state: "stopped" }),
  });
  assert.equal(stopped.snap?.state, "stopped");
});

test("elapsed formatting uses m:ss and h:mm:ss", () => {
  assert.equal(formatElapsed(0), "0:00");
  assert.equal(formatElapsed(4000), "0:04");
  assert.equal(formatElapsed(65_000), "1:05");
  assert.equal(formatElapsed(3_661_000), "1:01:01");
});

test("live elapsed ticks from started_at; ended runs freeze", () => {
  const start = Date.parse("2026-12-21T08:12:04Z");
  assert.equal(elapsedMs(snap(), start + 12_000), 12_000);
  const ended = snap({
    state: "done",
    ended_at: "2026-12-21T08:14:04Z",
    elapsed_s: 120,
  });
  assert.equal(elapsedMs(ended, start + 999_000), 120_000);
});

test("files touched count prefers the accurate total when the list is capped", () => {
  assert.equal(filesTouchedCount(snap()), 2);
  assert.equal(
    filesTouchedCount(snap({
      files_touched: ["a.ts"],
      files_touched_count: 80,
    })),
    80,
  );
});

test("clicking files toggles the expanded list", () => {
  const live = reduceStrip(EMPTY_STRIP, {
    type: "hydrate",
    threadId: "th-1",
    snap: snap(),
  });
  assert.equal(live.filesOpen, false);
  const open = reduceStrip(live, { type: "toggle_files" });
  assert.equal(open.filesOpen, true);
  const closed = reduceStrip(open, { type: "toggle_files" });
  assert.equal(closed.filesOpen, false);
});

test("steer delivery moves Queued for next step to Delivered", () => {
  assert.equal(steerBadge("queued"), "Queued for next step");
  assert.equal(steerBadge("delivered"), "Delivered");
  const queued: SteerMsg = {
    id: "steer-1",
    thread_id: "th-1",
    run_id: "run-1",
    text: "prefer the smaller snap radius",
    status: "queued",
  };
  const parsed = parseSteer({ ...queued, status: "queued" });
  assert.equal(parsed?.status, "queued");
  let state = reduceStrip(EMPTY_STRIP, {
    type: "hydrate",
    threadId: "th-1",
    snap: snap({ state: "steering" }),
  });
  state = reduceStrip(state, { type: "steer", steer: queued });
  assert.equal(state.steers[0]?.status, "queued");
  assert.equal(steerBadge(state.steers[0]!.status), "Queued for next step");
  state = reduceStrip(state, {
    type: "steer",
    steer: { ...queued, status: "delivered" },
  });
  assert.equal(state.steers.length, 1);
  assert.equal(state.steers[0]?.status, "delivered");
  assert.equal(steerBadge(state.steers[0]!.status), "Delivered");
  // A late queued echo must not rewind a delivered badge.
  state = reduceStrip(state, { type: "steer", steer: queued });
  assert.equal(state.steers[0]?.status, "delivered");
});

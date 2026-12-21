import assert from "node:assert/strict";
import { test } from "node:test";
import {
  EMPTY_STRIP,
  draftAfterSteer,
  elapsedMs,
  filesTouchedCount,
  followUpComposerText,
  formatElapsed,
  isActiveState,
  isNewerSnap,
  mergeHydrateSnap,
  parseControlError,
  parseProgress,
  parseSteer,
  reduceStrip,
  requestSteer,
  requestStop,
  shouldApplyToThread,
  steerBadge,
  stripVisible,
  type FetchLike,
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

test("undelivered steers show Not delivered and stay terminal", () => {
  assert.equal(steerBadge("not_delivered"), "Not delivered");
  const parsed = parseSteer({
    id: "steer-2",
    thread_id: "th-1",
    run_id: "run-1",
    text: "too late",
    status: "not_delivered",
  });
  assert.equal(parsed?.status, "not_delivered");
  let state = reduceStrip(EMPTY_STRIP, {
    type: "hydrate",
    threadId: "th-1",
    snap: snap({ state: "stopped" }),
  });
  state = reduceStrip(state, {
    type: "steer",
    steer: {
      id: "steer-2", thread_id: "th-1", run_id: "run-1",
      text: "too late", status: "queued",
    },
  });
  state = reduceStrip(state, {
    type: "steer",
    steer: {
      id: "steer-2", thread_id: "th-1", run_id: "run-1",
      text: "too late", status: "not_delivered",
    },
  });
  assert.equal(state.steers[0]?.status, "not_delivered");
  state = reduceStrip(state, {
    type: "steer",
    steer: {
      id: "steer-2", thread_id: "th-1", run_id: "run-1",
      text: "too late", status: "queued",
    },
  });
  assert.equal(state.steers[0]?.status, "not_delivered");
});

test("stale run_id snapshots cannot replace a newer live run", () => {
  const live = snap({ run_id: "run-new", started_at: "2026-12-21T09:00:00Z" });
  const stale = snap({
    run_id: "run-old",
    started_at: "2026-12-21T08:00:00Z",
    state: "done",
  });
  assert.equal(isNewerSnap(live, stale), false);
  let state = reduceStrip(EMPTY_STRIP, {
    type: "hydrate", threadId: "th-1", snap: live,
  });
  state = reduceStrip(state, { type: "progress", snap: stale });
  assert.equal(state.snap?.run_id, "run-new");
  const newer = snap({ run_id: "run-newer", started_at: "2026-12-21T10:00:00Z" });
  state = reduceStrip(state, { type: "progress", snap: newer });
  assert.equal(state.snap?.run_id, "run-newer");
});

test("reconnect hydrate prefers a terminal snapshot over a stale Running strip", () => {
  const live = snap({ state: "running" });
  const done = snap({ state: "done", ended_at: "2026-12-21T08:14:04Z", elapsed_s: 120 });
  const merged = mergeHydrateSnap(live, done);
  assert.equal(merged?.state, "done");
  const kept = mergeHydrateSnap(done, live);
  assert.equal(kept?.state, "done");
});

test("Stop and Steer error helpers keep the daemon message", () => {
  assert.equal(parseControlError(409, { error: "no steerable run on this thread" }, "Steer failed"),
    "no steerable run on this thread");
  assert.equal(parseControlError(500, {}, "Stop failed"), "Stop failed (500)");
});

test("steer results apply only to the originating focused thread", () => {
  assert.equal(shouldApplyToThread("th-1", "th-1"), true);
  assert.equal(shouldApplyToThread("th-2", "th-1"), false);
  assert.equal(shouldApplyToThread(null, "th-1"), false);
});

function fakeFetch(status: number, body: unknown, fail?: Error): FetchLike {
  return async () => {
    if (fail) throw fail;
    return {
      ok: status >= 200 && status < 300,
      status,
      json: async () => body,
    };
  };
}

test("requestStop surfaces daemon errors from a fake fetch", async () => {
  const missing = await requestStop(fakeFetch(200, { ok: true }), null);
  assert.equal(missing.ok, false);
  if (!missing.ok) assert.equal(missing.error, "no thread focused");
  const denied = await requestStop(
    fakeFetch(409, { error: "no active run on this thread" }),
    "th-1",
  );
  assert.equal(denied.ok, false);
  if (!denied.ok) assert.equal(denied.error, "no active run on this thread");
  const boom = await requestStop(fakeFetch(200, {}, new Error("network down")), "th-1");
  assert.equal(boom.ok, false);
  if (!boom.ok) assert.equal(boom.error, "network down");
  const ok = await requestStop(fakeFetch(200, { ok: true }), "th-1");
  assert.equal(ok.ok, true);
});

test("requestSteer keeps the draft on error and isolates a thread switch", async () => {
  const failed = await requestSteer(
    fakeFetch(409, { error: "no steerable run on this thread" }),
    "th-1",
    "keep going",
    "th-1",
  );
  assert.equal(failed.result.ok, false);
  if (!failed.result.ok) assert.equal(failed.result.error, "no steerable run on this thread");
  assert.equal(failed.apply, false);
  assert.equal(draftAfterSteer(failed.result, "keep going"), "keep going");

  const switched = await requestSteer(
    fakeFetch(200, { id: "steer-1", run_id: "run-1", text: "keep going" }),
    "th-1",
    "keep going",
    "th-2",
  );
  assert.equal(switched.result.ok, true);
  assert.equal(switched.apply, false);
  assert.equal(switched.steer?.id, "steer-1");

  const applied = await requestSteer(
    fakeFetch(200, { id: "steer-2", run_id: "run-1", text: "keep going" }),
    "th-1",
    "keep going",
    "th-1",
  );
  assert.equal(applied.result.ok, true);
  assert.equal(applied.apply, true);
  assert.equal(draftAfterSteer(applied.result, "keep going"), "");
  assert.equal(followUpComposerText("send this later"), "send this later");
});

test("a finished run snapshot is not revived by a late running event", () => {
  const done = snap({ state: "done", ended_at: "2026-12-21T08:14:04Z" });
  const late = snap({ state: "running" });
  assert.equal(isNewerSnap(done, late), false);
});

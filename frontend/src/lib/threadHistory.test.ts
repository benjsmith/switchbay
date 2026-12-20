import assert from "node:assert/strict";
import { test } from "node:test";
import {
  SHARED_KILL_CONFIRM,
  historySelectionRevive,
  needsSharedKillConfirm,
  parseThreadHistory,
} from "./threadHistory.ts";

test("shared threads ask before archive; local threads do not", () => {
  assert.equal(needsSharedKillConfirm({ group: true }), true);
  assert.equal(needsSharedKillConfirm({ group: false }), false);
  assert.equal(needsSharedKillConfirm({}), false);
  assert.match(SHARED_KILL_CONFIRM, /shared thread/i);
  assert.match(SHARED_KILL_CONFIRM, /\/thread-history/);
});

test("/thread-history list and revive parse cleanly", () => {
  assert.deepEqual(parseThreadHistory("/thread-history"), { action: "list" });
  assert.deepEqual(parseThreadHistory("/thread-history list"), { action: "list" });
  assert.deepEqual(parseThreadHistory("/thread-history revive 5"), {
    action: "revive",
    target: "5",
  });
  assert.deepEqual(parseThreadHistory("/thread-history revive a7cg64b"), {
    action: "revive",
    target: "a7cg64b",
  });
  assert.deepEqual(
    parseThreadHistory('/thread-history revive "project alpha design workshop"'),
    { action: "revive", target: "project alpha design workshop" },
  );
  assert.deepEqual(
    parseThreadHistory("/thread-history revive project alpha design workshop"),
    { action: "revive", target: "project alpha design workshop" },
  );
  assert.equal(parseThreadHistory("/view sales"), null);
});

test("selecting a History row revives that thread and closes the tab", () => {
  assert.deepEqual(
    historySelectionRevive({ thread_id: "abc123" }),
    { thread_id: "abc123", close_tab: true },
  );
});

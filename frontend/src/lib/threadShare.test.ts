import assert from "node:assert/strict";
import { test } from "node:test";
import {
  INVOKE_COST_HINT,
  canOpenLocalThread,
  canPost,
  showShareButton,
  canSelectPickerChild,
  lockedUrl,
  orderedPickerChildren,
  joinedLocalThreadId,
  parseInvite,
  shouldSpeakShared,
  statusReason,
} from "./threadShare.ts";

test("an invite token is taken out of surrounding text", () => {
  const token = "switchbay-share:v1.aaa.bbb";
  assert.equal(parseInvite(`please join ${token} thanks`), token);
});

test("a successful join payload names the new local thread", () => {
  assert.equal(
    joinedLocalThreadId({ thread: { local_thread_id: "th-shared" } }),
    "th-shared",
  );
  assert.equal(joinedLocalThreadId({ thread: null }), null);
  assert.equal(joinedLocalThreadId({}), null);
});

test("text without a share token is rejected", () => {
  assert.equal(parseInvite("https://example.test/not-a-share"), null);
  assert.equal(parseInvite("switchbay-share:v1.noseparator"), null);
});

test("owners and editors can post; viewers cannot", () => {
  assert.equal(canPost("owner"), true);
  assert.equal(canPost("editor"), true);
  assert.equal(canPost("viewer"), false);
  assert.equal(canPost(null), false);
});

test("a missing sync server is explained in plain language", () => {
  assert.equal(
    statusReason({ enabled: false, reason: "no_sync_server" }),
    "Set a sync server URL before sharing a thread.",
  );
  assert.equal(statusReason({ enabled: true, reason: "" }), "");
});

test("a locked policy rejects a different server URL", () => {
  const status = { lock: true, server_url: "https://sync.example" };
  assert.equal(lockedUrl(status, "https://other.example"), null);
  assert.equal(lockedUrl(status, "https://sync.example/"), "https://sync.example");
});

test("an unlocked policy keeps the URL the user typed", () => {
  assert.equal(
    lockedUrl({ lock: false, server_url: "" }, "http://127.0.0.1:8443/"),
    "http://127.0.0.1:8443",
  );
});

test("shared-thread speech skips remote humans and other agents", () => {
  assert.equal(shouldSpeakShared({ senderKind: "person", invokedBy: "", selfId: "me" }), false);
  assert.equal(shouldSpeakShared({ senderKind: "agent", invokedBy: "other", selfId: "me" }), false);
  assert.equal(shouldSpeakShared({ senderKind: "agent", invokedBy: "me", selfId: "me" }), true);
  assert.equal(shouldSpeakShared({ localRun: true, senderKind: "person", selfId: "me" }), true);
});

test("invoke confirm states the runner pays with their own model", () => {
  assert.equal(
    INVOKE_COST_HINT,
    "Invoking runs on your model and uses your token quota.",
  );
});

test("viewers can open a local thread and cannot post to the group", () => {
  assert.equal(canOpenLocalThread(true), true);
  assert.equal(canOpenLocalThread(false), false);
  assert.equal(canPost("viewer"), false);
  assert.equal(canPost("editor"), true);
});

test("the Share button hides when policy disables sharing", () => {
  assert.equal(showShareButton({
    feature_enabled: false,
    reason: "disabled_by_policy",
    shared: false,
  }), false);
  assert.equal(showShareButton({
    feature_enabled: false,
    reason: "policy_disabled",
    shared: false,
  }), false);
  assert.equal(showShareButton({
    feature_enabled: true,
    reason: "no_sync_server",
    shared: false,
  }), true);
  assert.equal(showShareButton({
    feature_enabled: false,
    reason: "disabled_by_policy",
    shared: true,
  }), true);
  assert.equal(showShareButton(null), false);
});

test("picker lists own local threads first and keeps teammates unselectable", () => {
  const ordered = orderedPickerChildren([
    { thread_id: "peer", title: "Bea notes", selectable: false, own: false },
    { thread_id: "mine", title: "Planning", selectable: true, own: true },
  ]);
  assert.deepEqual(ordered.map((row) => row.thread_id), ["mine", "peer"]);
  assert.equal(canSelectPickerChild(ordered[0]), true);
  assert.equal(canSelectPickerChild(ordered[1]), false);
});

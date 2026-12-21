import assert from "node:assert/strict";
import { test } from "node:test";
import type { TabSpec } from "../ws.ts";
import {
  fileBindPayload,
  isCustomTab,
  isHtmlPath,
  isUnboundOrBroken,
  normalizeFileTargetPath,
  parseCustomTabTarget,
  previewBindNote,
  previewBindPayload,
  unboundReason,
} from "./customTabTarget.ts";

const unboundTab: TabSpec = {
  id: "game",
  title: "Game",
  kind: "custom",
  source: "user",
};

test("legacy custom tab without target is custom and unbound", () => {
  assert.equal(isCustomTab(unboundTab), true);
  assert.equal(isUnboundOrBroken(unboundTab), true);
  assert.equal(unboundReason(unboundTab), "No target bound");
});

test("reserved user kinds without target stay non-custom", () => {
  const term: TabSpec = {
    id: "term-1",
    title: "Terminal",
    kind: "terminal",
    source: "user",
  };
  assert.equal(isCustomTab(term), false);
});

test("parse accepts the three typed targets", () => {
  assert.deepEqual(parseCustomTabTarget({ type: "preview", server: "game" }), {
    type: "preview",
    server: "game",
  });
  assert.deepEqual(parseCustomTabTarget({ type: "file", path: "dist/game.html" }), {
    type: "file",
    path: "dist/game.html",
  });
  assert.deepEqual(parseCustomTabTarget({ type: "report", slug: "weekly" }), {
    type: "report",
    slug: "weekly",
  });
});

test("file target rejects path traversal and absolute paths", () => {
  assert.equal(normalizeFileTargetPath("../secret.txt"), null);
  assert.equal(normalizeFileTargetPath("dist/../../etc/passwd"), null);
  assert.equal(normalizeFileTargetPath("/etc/passwd"), null);
  assert.equal(normalizeFileTargetPath("C:/Windows/notepad.exe"), null);
  assert.equal(fileBindPayload("..\\x"), null);
  assert.equal(parseCustomTabTarget({ type: "file", path: "../x" }), null);
});

test("broken file and preview reasons name the missing target", () => {
  const fileTab: TabSpec = {
    ...unboundTab,
    target: { type: "file", path: "dist/game.html" },
    target_status: { state: "broken", reason: "File not found: `dist/game.html`" },
  };
  assert.equal(isUnboundOrBroken(fileTab), true);
  assert.equal(unboundReason(fileTab, fileTab.target_status), "File not found: `dist/game.html`");

  const previewTab: TabSpec = {
    ...unboundTab,
    target: { type: "preview", server: "game" },
  };
  assert.equal(
    unboundReason(previewTab),
    "Preview server `game` is not configured",
  );
});

test("bound status is not treated as unbound", () => {
  const tab: TabSpec = {
    ...unboundTab,
    target: { type: "report", slug: "weekly" },
    target_status: { state: "bound" },
  };
  assert.equal(isUnboundOrBroken(tab, tab.target_status), false);
});

test("preview bind helpers and empty-server note", () => {
  assert.deepEqual(previewBindPayload("game"), { type: "preview", server: "game" });
  assert.equal(previewBindPayload("../x"), null);
  assert.equal(previewBindNote([]), "No preview servers are declared in this workspace yet.");
  assert.equal(previewBindNote([{ id: "game", title: "Game" }]), null);
});

test("html paths are detected for read-only preview", () => {
  assert.equal(isHtmlPath("dist/game.html"), true);
  assert.equal(isHtmlPath("notes.md"), false);
});

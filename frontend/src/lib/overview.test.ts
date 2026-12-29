import assert from "node:assert/strict";
import { test } from "node:test";
import {
  defaultLandingTabId,
  editorEmptyHint,
  landingTabOnProfileSwitch,
  editorExternalConfigured,
  overviewWikiLabel,
  previewStartHint,
  startPreviewAction,
  PREVIEW_EMPTY_HINT,
} from "./overview.ts";

test("plain workspace lands on Overview even when Intro is pinned first", () => {
  const mode = {
    workspace_kind: "plain",
    wiki: { enabled: false },
    tabs: [
      { id: "intro", kind: "intro" },
      { id: "overview", kind: "overview" },
      { id: "projects", kind: "projects" },
      { id: "agents", kind: "agents" },
    ],
  };
  assert.equal(defaultLandingTabId(mode), "overview");
});

test("plain workspace without Overview falls back to the first tab", () => {
  const mode = {
    workspace_kind: "plain",
    wiki: { enabled: false },
    tabs: [
      { id: "projects", kind: "projects" },
      { id: "agents", kind: "agents" },
    ],
  };
  assert.equal(defaultLandingTabId(mode), "projects");
});

test("wiki workspace keeps its current first-tab landing", () => {
  const mode = {
    workspace_kind: "wiki",
    wiki: { enabled: true },
    tabs: [
      { id: "graph", kind: "graph" },
      { id: "overview", kind: "overview" },
      { id: "projects", kind: "projects" },
    ],
  };
  assert.equal(defaultLandingTabId(mode), "graph");
});

test("Coder lands on Live Preview when that tab is configured", () => {
  const mode = {
    workspace_kind: "wiki",
    wiki: { enabled: true },
    product: { landing_tab: "live-preview" },
    tabs: [
      { id: "editor", kind: "markdown" },
      { id: "live-preview", kind: "live-preview" },
      { id: "overview", kind: "overview" },
    ],
  };
  assert.equal(defaultLandingTabId(mode), "live-preview");
});

test("a profile switch lands on the configured tab once it is visible", () => {
  const mode = {
    workspace_kind: "wiki" as const,
    wiki: { enabled: true },
    product: { landing_tab: "live-preview" },
    tabs: [
      { id: "editor", kind: "markdown" },
      { id: "live-preview", kind: "live-preview" },
    ],
  };
  assert.equal(landingTabOnProfileSwitch("full", "coding", mode, ["editor"]), null);
  assert.equal(
    landingTabOnProfileSwitch("full", "coding", mode, ["editor", "live-preview"]),
    "live-preview",
  );
  assert.equal(
    landingTabOnProfileSwitch("coding", "coding", mode, ["editor", "live-preview"]),
    null,
  );
});

test("editor empty hint mentions Graph only when that tab is visible", () => {
  assert.equal(
    editorEmptyHint([{ id: "graph", kind: "graph" }, { id: "editor", kind: "markdown" }]),
    "Pick a page in the Browser, or click a node in the Graph tab, to edit it here.",
  );
  assert.equal(
    editorEmptyHint([{ id: "editor", kind: "markdown" }, { id: "live-preview", kind: "live-preview" }]),
    "Pick a page in the Browser to edit it here.",
  );
});

test("wiki workspace with Intro pinned first still lands on Intro", () => {
  const mode = {
    workspace_kind: "wiki",
    wiki: { enabled: true },
    tabs: [
      { id: "intro", kind: "intro" },
      { id: "graph", kind: "graph" },
      { id: "overview", kind: "overview" },
    ],
  };
  assert.equal(defaultLandingTabId(mode), "intro");
});

test("empty preview servers produce the Start Preview hint", () => {
  assert.equal(previewStartHint([]), PREVIEW_EMPTY_HINT);
  assert.equal(previewStartHint(undefined), PREVIEW_EMPTY_HINT);
  assert.equal(previewStartHint([{ name: "web" }]), null);
});

test("Start Preview detects a command when no server is declared", () => {
  assert.deepEqual(startPreviewAction([]), {
    hint: PREVIEW_EMPTY_HINT,
    scrollToPreview: false,
    detect: true,
  });
  assert.deepEqual(startPreviewAction(undefined), {
    hint: PREVIEW_EMPTY_HINT,
    scrollToPreview: false,
    detect: true,
  });
  assert.deepEqual(startPreviewAction([{ id: "web", default: true }]), {
    hint: null,
    scrollToPreview: false,
    detect: false,
  });
});

test("editor.external is configured only for a known preset string", () => {
  assert.equal(editorExternalConfigured({ preset: "cursor" }), true);
  assert.equal(editorExternalConfigured({ preset: "custom", command: "hx {path}" }), true);
  assert.equal(editorExternalConfigured({ preset: null }), false);
  assert.equal(editorExternalConfigured({ preset: true }), false);
  assert.equal(editorExternalConfigured(null), false);
});

test("wiki status label reports enabled location or off", () => {
  assert.equal(
    overviewWikiLabel({ enabled: true, location: "/tmp/ws/wiki" }),
    "Wiki enabled at /tmp/ws/wiki",
  );
  assert.equal(overviewWikiLabel({ enabled: false }), "Wiki is off for this workspace");
});

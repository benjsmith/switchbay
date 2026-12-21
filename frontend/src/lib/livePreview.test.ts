import assert from "node:assert/strict";
import { test } from "node:test";
import {
  PREVIEW_SANDBOX,
  allowAlwaysEnabled,
  approvalNeeded,
  candidateToServer,
  declaredByLabel,
  previewBadgeState,
  previewCustomTabBinding,
  previewFrameUrl,
  showPreviewIframe,
  startPreviewPlan,
} from "./livePreview.ts";
import { startPreviewAction } from "./overview.ts";

test("Live Preview iframe uses the isolated preview origin and sandbox", () => {
  assert.equal(
    PREVIEW_SANDBOX,
    "allow-scripts allow-same-origin allow-forms allow-popups allow-modals allow-downloads",
  );
  assert.equal(
    previewFrameUrl({
      id: "web",
      url: "http://demo.localhost:8769/",
      state: "running",
    }),
    "http://demo.localhost:8769/",
  );
  assert.equal(
    previewFrameUrl({
      id: "docs",
      url: "http://demo.localhost:8769/_sb/docs/",
      default: false,
    }),
    "http://demo.localhost:8769/_sb/docs/",
  );
});

test("stopped or unapproved servers show a placeholder instead of an iframe", () => {
  assert.equal(showPreviewIframe({ id: "web", state: "stopped", url: "http://x/" }), false);
  assert.equal(showPreviewIframe({
    id: "web",
    state: "not_approved",
    approval_status: "needs_approval",
    url: "http://x/",
  }), false);
  assert.equal(showPreviewIframe({
    id: "web",
    state: "running",
    url: "http://demo.localhost:8769/",
  }), true);
  assert.equal(previewBadgeState({ id: "web", state: "failed" }), "failed");
});

test("approval card disables Allow always when the script is unresolvable", () => {
  const server = {
    id: "web",
    command: ["npx", "vite"],
    cwd: ".",
    approval_status: "needs_approval",
    approval_changes: ["argv changed"],
    resolved_scripts: { "pkg:dev": "vite --port 5173" },
    declared_by: { kind: "agent", thread_id: "t-1" },
    resolvable: false,
    allow_always_permitted: false,
  };
  assert.equal(approvalNeeded(server), true);
  assert.equal(allowAlwaysEnabled(server), false);
  assert.equal(declaredByLabel(server.declared_by), "agent t-1");
  assert.equal(allowAlwaysEnabled({ id: "web", resolvable: true }), true);
});

test("Overview Start Preview starts a declared default or detects", () => {
  assert.deepEqual(startPreviewPlan([]), { kind: "detect", serverId: null });
  assert.deepEqual(
    startPreviewPlan([{ id: "docs" }, { id: "web", default: true }]),
    { kind: "start_default", serverId: "web" },
  );
  assert.equal(startPreviewAction([{ id: "web" }]).detect, false);
  const declared = candidateToServer({
    id: "dev",
    title: "Dev server",
    cwd: ".",
    command: ["npm", "run", "dev", "--", "--port", "{port}"],
  });
  assert.equal(declared?.id, "dev");
  assert.deepEqual(declared?.command, ["npm", "run", "dev", "--", "--port", "{port}"]);
});

test("preview custom tabs bind a declared server and fall back when missing", () => {
  const servers = [{ id: "game", title: "Game", url: "http://demo.localhost:8769/" }];
  assert.deepEqual(previewCustomTabBinding("game", servers), {
    bound: true,
    server: servers[0],
    reason: null,
  });
  assert.equal(previewCustomTabBinding("missing", servers).bound, false);
  assert.match(
    previewCustomTabBinding("missing", servers).reason || "",
    /not configured/,
  );
  assert.equal(previewCustomTabBinding("", servers).bound, false);
});

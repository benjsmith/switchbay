import assert from "node:assert/strict";
import { test } from "node:test";
import {
  PREVIEW_SANDBOX,
  allowAlwaysEnabled,
  approvalEditsDiffer,
  approvalNeeded,
  candidateToServer,
  declaredByLabel,
  openLivePreviewFromOverview,
  peekPreviewFocus,
  previewBadgeState,
  previewCustomTabBinding,
  previewFrameUrl,
  resetPreviewFocus,
  showPreviewIframe,
  startPreviewPlan,
  submitPreviewApproval,
  takePreviewFocus,
  type PreviewServerRow,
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

test("approval edits are declared before the new fingerprint is approved", async () => {
  const calls: string[] = [];
  const stored: PreviewServerRow = {
    id: "dev",
    command: ["npm", "run", "dev"],
    cwd: ".",
    fingerprint: "old-fp",
    state: "not_approved",
  };
  const result = await submitPreviewApproval({
    server: stored,
    decision: "allow_once",
    commandText: "python server.py",
    cwd: "frontend",
    post: async (path, body) => {
      calls.push(path);
      if (path === "/api/preview/declare") {
        const server = body.server as { command?: string[]; cwd?: string };
        assert.deepEqual(server.command, ["python", "server.py"]);
        assert.equal(server.cwd, "frontend");
        return { status: 200, body: { ok: true } };
      }
      assert.equal(body.expected_fingerprint, "new-fp");
      assert.equal(body.decision, "allow_once");
      return { status: 200, body: { ok: true, server: { ...stored, fingerprint: "new-fp" } } };
    },
    reloadServer: async () => ({
      ...stored,
      command: ["python", "server.py"],
      cwd: "frontend",
      fingerprint: "new-fp",
    }),
  });
  assert.deepEqual(calls, ["/api/preview/declare", "/api/preview/approve"]);
  assert.equal(result.status, 200);
  assert.equal(approvalEditsDiffer(stored, "python server.py", "frontend"), true);
  assert.equal(approvalEditsDiffer(stored, "npm run dev", "."), false);
});

test("unchanged approval sends the fingerprint the card displayed", async () => {
  const calls: string[] = [];
  const stored: PreviewServerRow = {
    id: "dev",
    command: ["npm", "run", "dev"],
    cwd: ".",
    fingerprint: "shown-fp",
  };
  await submitPreviewApproval({
    server: stored,
    decision: "allow_always",
    commandText: "npm run dev",
    cwd: ".",
    post: async (path, body) => {
      calls.push(path);
      assert.equal(body.expected_fingerprint, "shown-fp");
      return { status: 200, body: {} };
    },
    reloadServer: async () => stored,
  });
  assert.deepEqual(calls, ["/api/preview/approve"]);
});

test("Overview Start Preview keeps the detected card until the tab mounts", async () => {
  resetPreviewFocus();
  const original = globalThis.fetch;
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/api/preview/servers")) {
      return new Response(JSON.stringify({ servers: [] }), { status: 200 });
    }
    if (url.includes("/api/preview/detect")) {
      return new Response(JSON.stringify({
        id: "dev",
        title: "Dev server",
        cwd: ".",
        command: ["npm", "run", "dev"],
      }), { status: 200 });
    }
    return new Response("{}", { status: 200, headers: init?.headers });
  }) as typeof fetch;
  let switched = false;
  try {
    await openLivePreviewFromOverview(() => {
      switched = true;
      assert.equal(peekPreviewFocus()?.candidate?.id, "dev");
      return true;
    });
  } finally {
    globalThis.fetch = original;
  }
  assert.equal(switched, true);
  const pending = takePreviewFocus();
  assert.equal(pending?.candidate?.id, "dev");
  assert.equal(pending?.blank, false);
  assert.equal(peekPreviewFocus(), null);
  resetPreviewFocus();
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

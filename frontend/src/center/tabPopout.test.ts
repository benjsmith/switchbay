import assert from "node:assert/strict";
import { test } from "node:test";
import {
  DEFAULT_POPOUT_GEOMETRY,
  GEOMETRY_STORAGE_KEY,
  MIN_POPOUT_HEIGHT,
  MIN_POPOUT_WIDTH,
  POPUP_BLOCKED_NOTICE,
  SESSION_STORAGE_KEY,
  TabPopoutController,
  buildPopoutUrl,
  clampGeometry,
  loadGeometry,
  loadSessions,
  neighborTabId,
  parsePopoutSearch,
  sanitizeGeometry,
  saveGeometry,
  windowFeatures,
  workspaceKey,
  type OpenedWindow,
  type ScreenBounds,
  type StorageLike,
} from "./tabPopout.ts";

function memStorage(seed: Record<string, string> = {}): StorageLike {
  const map = new Map(Object.entries(seed));
  return {
    getItem: (key) => map.get(key) ?? null,
    setItem: (key, value) => { map.set(key, value); },
    removeItem: (key) => { map.delete(key); },
  };
}

function fakeWindow(): OpenedWindow & { focused: number } {
  return {
    closed: false,
    focused: 0,
    focus() { this.focused += 1; },
    close() { this.closed = true; },
  };
}

const SCREEN: ScreenBounds = { x: 0, y: 0, width: 1440, height: 900 };
const WS = "/wiki/home";
const OTHER = "/wiki/other";

test("clamp raises undersized windows to the minimum dimensions", () => {
  const clamped = clampGeometry({ x: 10, y: 10, width: 80, height: 40 }, SCREEN);
  assert.equal(clamped.width, MIN_POPOUT_WIDTH);
  assert.equal(clamped.height, MIN_POPOUT_HEIGHT);
});

test("clamp shrinks a window that is larger than the current screen", () => {
  const clamped = clampGeometry({ x: 0, y: 0, width: 4000, height: 3000 }, SCREEN);
  assert.equal(clamped.width, SCREEN.width);
  assert.equal(clamped.height, SCREEN.height);
  assert.equal(clamped.x, SCREEN.x);
  assert.equal(clamped.y, SCREEN.y);
});

test("off-screen geometry from a disconnected monitor is brought back on-screen", () => {
  const clamped = clampGeometry(
    { x: 3200, y: -400, width: 900, height: 700 },
    SCREEN,
  );
  assert.ok(clamped.x >= SCREEN.x);
  assert.ok(clamped.y >= SCREEN.y);
  assert.ok(clamped.x + clamped.width <= SCREEN.x + SCREEN.width);
  assert.ok(clamped.y + clamped.height <= SCREEN.y + SCREEN.height);
});

test("sanitize falls back to defaults when stored geometry is garbage", () => {
  const geo = sanitizeGeometry({ x: "nope", width: null }, SCREEN);
  assert.deepEqual(geo, clampGeometry(DEFAULT_POPOUT_GEOMETRY, SCREEN));
});

test("geometry persists per workspace and tab without mixing workspaces", () => {
  const storage = memStorage();
  saveGeometry(storage, WS, "report", { x: 40, y: 50, width: 800, height: 600 }, SCREEN);
  saveGeometry(storage, OTHER, "report", { x: 12, y: 18, width: 640, height: 480 }, SCREEN);
  const home = loadGeometry(storage, `${WS}/`, "report", SCREEN);
  const other = loadGeometry(storage, OTHER, "report", SCREEN);
  assert.deepEqual(home, { x: 40, y: 50, width: 800, height: 600 });
  assert.deepEqual(other, { x: 12, y: 18, width: 640, height: 480 });
  const raw = storage.getItem(GEOMETRY_STORAGE_KEY);
  assert.ok(raw && raw.includes(workspaceKey(WS)));
  assert.equal(raw?.includes(".workbench"), false);
});

test("loadGeometry reclamps a saved off-screen rectangle to the current screen", () => {
  const storage = memStorage();
  storage.setItem(GEOMETRY_STORAGE_KEY, JSON.stringify({
    [WS]: { preview: { x: 5000, y: 5000, width: 880, height: 640 } },
  }));
  const geo = loadGeometry(storage, WS, "preview", SCREEN);
  assert.ok(geo.x + geo.width <= SCREEN.width);
  assert.ok(geo.y + geo.height <= SCREEN.height);
  assert.ok(geo.x >= 0 && geo.y >= 0);
});

test("parsePopoutSearch binds tab identity and workspace on the same origin query", () => {
  assert.equal(parsePopoutSearch(""), null);
  assert.equal(parsePopoutSearch("?sy_popout=1&tab=report"), null);
  assert.deepEqual(
    parsePopoutSearch("?sy_popout=1&tab=report&ws=/wiki/home/"),
    { tabId: "report", workspace: "/wiki/home" },
  );
});

test("buildPopoutUrl keeps the opener origin and encodes workspace plus tab", () => {
  const url = buildPopoutUrl("http://127.0.0.1:8765", "report", "/wiki/home/");
  const parsed = new URL(url);
  assert.equal(parsed.origin, "http://127.0.0.1:8765");
  assert.equal(parsed.searchParams.get("sy_popout"), "1");
  assert.equal(parsed.searchParams.get("tab"), "report");
  assert.equal(parsed.searchParams.get("ws"), "/wiki/home");
});

test("popOut marks the tab popped only after window.open succeeds", () => {
  const storage = memStorage();
  const opened: string[] = [];
  const win = fakeWindow();
  const ctl = new TabPopoutController(
    storage,
    (url, name, features) => {
      opened.push(`${name}|${features}|${url}`);
      return win;
    },
    () => SCREEN,
    "http://127.0.0.1:8765",
  );
  const result = ctl.popOut(WS, "report");
  assert.equal(result.ok, true);
  assert.equal(ctl.isPopped(WS, "report"), true);
  assert.deepEqual(loadSessions(storage, WS), ["report"]);
  assert.equal(opened.length, 1);
  assert.match(opened[0]!, /sy-popout:\/wiki\/home:report/);
});

test("popup-blocked fallback leaves the tab in the strip and sets an inline notice", () => {
  const storage = memStorage();
  const ctl = new TabPopoutController(
    storage,
    () => null,
    () => SCREEN,
    "http://127.0.0.1:8765",
  );
  const result = ctl.popOut(WS, "preview");
  assert.equal(result.ok, false);
  if (!result.ok) {
    assert.equal(result.blocked, true);
    assert.equal(result.notice, POPUP_BLOCKED_NOTICE);
  }
  assert.equal(ctl.isPopped(WS, "preview"), false);
  assert.deepEqual(loadSessions(storage, WS), []);
  assert.equal(ctl.blockedNotice, POPUP_BLOCKED_NOTICE);
});

test("returnTab clears popped state so the tab is back on the main strip", () => {
  const storage = memStorage();
  const win = fakeWindow();
  const ctl = new TabPopoutController(storage, () => win, () => SCREEN, "http://127.0.0.1:8765");
  ctl.popOut(WS, "report");
  ctl.returnTab(WS, "report", { x: 20, y: 30, width: 700, height: 500 });
  assert.equal(ctl.isPopped(WS, "report"), false);
  assert.deepEqual(loadSessions(storage, WS), []);
  assert.equal(win.closed, true);
  assert.deepEqual(loadGeometry(storage, WS, "report", SCREEN), {
    x: 20, y: 30, width: 700, height: 500,
  });
});

test("return-on-close reconciliation drops a tab whose window.closed is true", () => {
  const storage = memStorage();
  const win = fakeWindow();
  const ctl = new TabPopoutController(storage, () => win, () => SCREEN, "http://127.0.0.1:8765");
  ctl.popOut(WS, "report");
  win.closed = true;
  const returned = ctl.handleClosed(WS);
  assert.deepEqual(returned, ["report"]);
  assert.equal(ctl.isPopped(WS, "report"), false);
});

test("ping reconciliation returns ghost tabs that did not answer as alive", () => {
  const storage = memStorage();
  const ctl = new TabPopoutController(storage, () => fakeWindow(), () => SCREEN, "http://127.0.0.1:8765");
  ctl.markPopped(WS, "report");
  ctl.markPopped(WS, "preview");
  const returned = ctl.reconcile(WS, ["preview"]);
  assert.deepEqual(returned, ["report"]);
  assert.equal(ctl.isPopped(WS, "report"), false);
  assert.equal(ctl.isPopped(WS, "preview"), true);
});

test("restoreSessions reloads persisted popped tab ids for the workspace", () => {
  const storage = memStorage({
    [SESSION_STORAGE_KEY]: JSON.stringify({ [WS]: ["report", "preview"] }),
  });
  const ctl = new TabPopoutController(storage, () => fakeWindow(), () => SCREEN, "http://127.0.0.1:8765");
  assert.deepEqual(ctl.restoreSessions(WS).sort(), ["preview", "report"]);
  assert.equal(ctl.isPopped(WS, "report"), true);
  assert.equal(ctl.isPopped(OTHER, "report"), false);
});

test("neighborTabId keeps one remaining main-pane tab after a pop-out", () => {
  assert.equal(neighborTabId(["graph", "report", "preview"], "report", "report"), "preview");
  assert.equal(neighborTabId(["graph", "report", "preview"], "preview", "preview"), "report");
  assert.equal(neighborTabId(["graph"], "graph", "graph"), null);
  assert.equal(neighborTabId(["graph", "report"], "report", "graph"), "graph");
});

test("popOut on an already popped tab focuses the existing window", () => {
  const storage = memStorage();
  let opens = 0;
  const win = fakeWindow();
  const ctl = new TabPopoutController(
    storage,
    () => { opens += 1; return win; },
    () => SCREEN,
    "http://127.0.0.1:8765",
  );
  ctl.popOut(WS, "report");
  const again = ctl.popOut(WS, "report");
  assert.equal(again.ok, true);
  assert.equal(opens, 1);
  assert.equal(win.focused, 1);
});

test("rememberGeometry updates stored size after the pop-out moves or resizes", () => {
  const storage = memStorage();
  const ctl = new TabPopoutController(storage, () => fakeWindow(), () => SCREEN, "http://127.0.0.1:8765");
  ctl.rememberGeometry(WS, "report", { x: 100, y: 120, width: 50, height: 50 });
  const saved = loadGeometry(storage, WS, "report", SCREEN);
  assert.equal(saved.width, MIN_POPOUT_WIDTH);
  assert.equal(saved.height, MIN_POPOUT_HEIGHT);
  assert.equal(saved.x, 100);
  assert.equal(saved.y, 120);
});

test("windowFeatures includes the clamped geometry used to reopen", () => {
  const features = windowFeatures({ x: 11, y: 22, width: 800, height: 600 });
  assert.match(features, /width=800/);
  assert.match(features, /height=600/);
  assert.match(features, /left=11/);
  assert.match(features, /top=22/);
});

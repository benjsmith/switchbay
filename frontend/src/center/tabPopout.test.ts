import assert from "node:assert/strict";
import { test } from "node:test";
import {
  DEFAULT_POPOUT_GEOMETRY,
  GEOMETRY_STORAGE_KEY,
  MIN_POPOUT_HEIGHT,
  MIN_POPOUT_WIDTH,
  POPOUT_MISSING_ID_NOTICE,
  POPUP_BLOCKED_NOTICE,
  SESSION_STORAGE_KEY,
  TabPopoutController,
  buildPopoutUrl,
  clampGeometry,
  loadGeometry,
  loadSessions,
  neighborTabId,
  parsePopoutMessage,
  shouldCloseRemovedPopout,
  shouldDropMissingPopouts,
  parsePopoutSearch,
  readGeometryStore,
  readSessionStore,
  readWindowGeometry,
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

function fakeWindow(): OpenedWindow & { focused: number; closeCalls: number } {
  return {
    closed: false,
    focused: 0,
    closeCalls: 0,
    focus() { this.focused += 1; },
    close() {
      this.closeCalls += 1;
      this.closed = true;
    },
  };
}

const SCREEN: ScreenBounds = { x: 0, y: 0, width: 1440, height: 900 };
const SECONDARY: ScreenBounds = { x: 1440, y: 0, width: 1920, height: 1080 };
const WS = "/wiki/home";
const OTHER = "/wiki/other";

function controller(
  storage: StorageLike,
  openWindow: (url: string, name: string, features: string) => OpenedWindow | null = () => fakeWindow(),
  screens: ScreenBounds[] | null = [SCREEN],
) {
  return new TabPopoutController(storage, openWindow, () => screens, "http://127.0.0.1:8765");
}

test("clamp raises undersized windows to the minimum dimensions", () => {
  const clamped = clampGeometry({ x: 10, y: 10, width: 80, height: 40 }, [SCREEN]);
  assert.equal(clamped.width, MIN_POPOUT_WIDTH);
  assert.equal(clamped.height, MIN_POPOUT_HEIGHT);
  assert.equal(clamped.x, 10);
  assert.equal(clamped.y, 10);
});

test("clamp shrinks a window that is larger than the largest connected screen", () => {
  const clamped = clampGeometry({ x: 0, y: 0, width: 4000, height: 3000 }, [SCREEN]);
  assert.equal(clamped.width, SCREEN.width);
  assert.equal(clamped.height, SCREEN.height);
  assert.equal(clamped.x, 0);
  assert.equal(clamped.y, 0);
});

test("a rectangle on a connected secondary monitor is preserved exactly", () => {
  const geo = { x: 1600, y: 40, width: 900, height: 700 };
  assert.deepEqual(clampGeometry(geo, [SCREEN, SECONDARY]), geo);
});

test("a vanished-display rectangle falls back to the default position", () => {
  const clamped = clampGeometry(
    { x: 3200, y: -400, width: 900, height: 700 },
    [SCREEN],
  );
  assert.deepEqual(clamped, {
    x: DEFAULT_POPOUT_GEOMETRY.x,
    y: DEFAULT_POPOUT_GEOMETRY.y,
    width: 900,
    height: 700,
  });
});

test("without a connected-screen list, multi-monitor coordinates are kept", () => {
  const geo = { x: 3200, y: -400, width: 900, height: 700 };
  assert.deepEqual(clampGeometry(geo, null), geo);
});

test("sanitize falls back to defaults when stored geometry is garbage", () => {
  const geo = sanitizeGeometry({ x: "nope", width: null }, [SCREEN]);
  assert.deepEqual(geo, clampGeometry(DEFAULT_POPOUT_GEOMETRY, [SCREEN]));
});

test("geometry persists per workspace and tab without mixing workspaces", () => {
  const storage = memStorage();
  saveGeometry(storage, WS, "report", { x: 40, y: 50, width: 800, height: 600 }, [SCREEN]);
  saveGeometry(storage, OTHER, "report", { x: 12, y: 18, width: 640, height: 480 }, [SCREEN]);
  const home = loadGeometry(storage, `${WS}/`, "report", [SCREEN]);
  const other = loadGeometry(storage, OTHER, "report", [SCREEN]);
  assert.deepEqual(home, { x: 40, y: 50, width: 800, height: 600 });
  assert.deepEqual(other, { x: 12, y: 18, width: 640, height: 480 });
  const raw = storage.getItem(GEOMETRY_STORAGE_KEY);
  assert.ok(raw && raw.includes(workspaceKey(WS)));
  assert.equal(raw?.includes(".workbench"), false);
});

test("loadGeometry resets a vanished-display rectangle to the default position", () => {
  const storage = memStorage();
  storage.setItem(GEOMETRY_STORAGE_KEY, JSON.stringify({
    [WS]: { preview: { x: 5000, y: 5000, width: 880, height: 640 } },
  }));
  assert.deepEqual(loadGeometry(storage, WS, "preview", [SCREEN]), {
    x: DEFAULT_POPOUT_GEOMETRY.x,
    y: DEFAULT_POPOUT_GEOMETRY.y,
    width: 880,
    height: 640,
  });
});

test("readWindowGeometry saves inner size and outer position", () => {
  const geo = readWindowGeometry({
    screenX: 120,
    screenY: 80,
    outerWidth: 980,
    outerHeight: 760,
    innerWidth: 960,
    innerHeight: 720,
  });
  assert.deepEqual(geo, { x: 120, y: 80, width: 960, height: 720 });
});

test("corrupt and wrong-shape storage JSON falls back to empty stores", () => {
  const storage = memStorage({
    [GEOMETRY_STORAGE_KEY]: "{not-json",
    [SESSION_STORAGE_KEY]: JSON.stringify(["report"]),
  });
  assert.deepEqual(readGeometryStore(storage), {});
  assert.deepEqual(readSessionStore(storage), {});
  storage.setItem(GEOMETRY_STORAGE_KEY, JSON.stringify({ [WS]: ["nope"] }));
  storage.setItem(SESSION_STORAGE_KEY, "{also-bad");
  assert.deepEqual(readGeometryStore(storage), {});
  assert.deepEqual(loadSessions(storage, WS), []);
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

test("parsePopoutMessage rejects geometry with non-finite values", () => {
  assert.equal(parsePopoutMessage({ type: "geometry", workspace: WS, tabId: "report", geometry: { x: 1 } }), null);
  assert.equal(parsePopoutMessage({ type: "alive", workspace: WS, tabId: 12 }), null);
  assert.deepEqual(
    parsePopoutMessage({
      type: "geometry",
      workspace: WS,
      tabId: "report",
      geometry: { x: 10, y: 20, width: 800, height: 600 },
    }),
    { type: "geometry", workspace: WS, tabId: "report", geometry: { x: 10, y: 20, width: 800, height: 600 } },
  );
});

test("popOut marks the tab popped only after window.open succeeds", () => {
  const storage = memStorage();
  const opened: string[] = [];
  const win = fakeWindow();
  const ctl = controller(storage, (url, name, features) => {
    opened.push(`${name}|${features}|${url}`);
    return win;
  });
  const result = ctl.popOut(WS, "report");
  assert.equal(result.ok, true);
  assert.equal(ctl.isPopped(WS, "report"), true);
  assert.deepEqual(loadSessions(storage, WS), ["report"]);
  assert.equal(opened.length, 1);
  assert.match(opened[0]!, /sy-popout:\/wiki\/home:report/);
});

test("popup-blocked fallback leaves the tab in the strip and sets an inline notice", () => {
  const storage = memStorage();
  const ctl = controller(storage, () => null);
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

test("window.open throwing is treated as a blocked popup", () => {
  const storage = memStorage();
  const ctl = controller(storage, () => {
    throw new Error("blocked");
  });
  const result = ctl.popOut(WS, "preview");
  assert.equal(result.ok, false);
  if (!result.ok) assert.equal(result.notice, POPUP_BLOCKED_NOTICE);
  assert.equal(ctl.isPopped(WS, "preview"), false);
});

test("empty workspace key fails with a distinct notice and does not mark popped", () => {
  const storage = memStorage();
  const ctl = controller(storage);
  const result = ctl.popOut("", "report");
  assert.equal(result.ok, false);
  if (!result.ok) {
    assert.equal(result.blocked, false);
    assert.equal(result.notice, POPOUT_MISSING_ID_NOTICE);
  }
  assert.equal(ctl.blockedNotice, POPOUT_MISSING_ID_NOTICE);
  assert.deepEqual(loadSessions(storage, WS), []);
});

test("returnTab clears popped state so the tab is back on the main strip", () => {
  const storage = memStorage();
  const win = fakeWindow();
  const ctl = controller(storage, () => win);
  ctl.popOut(WS, "report");
  ctl.returnTab(WS, "report", { x: 20, y: 30, width: 700, height: 500 });
  assert.equal(ctl.isPopped(WS, "report"), false);
  assert.deepEqual(loadSessions(storage, WS), []);
  assert.equal(win.closed, true);
  assert.deepEqual(loadGeometry(storage, WS, "report", [SCREEN]), {
    x: 20, y: 30, width: 700, height: 500,
  });
});

test("return-on-close reconciliation drops a tab whose window.closed is true", () => {
  const storage = memStorage();
  const win = fakeWindow();
  const ctl = controller(storage, () => win);
  ctl.popOut(WS, "report");
  win.closed = true;
  const returned = ctl.handleClosed(WS);
  assert.deepEqual(returned, ["report"]);
  assert.equal(ctl.isPopped(WS, "report"), false);
  assert.equal(win.closeCalls, 0);
});

test("ping reconciliation returns ghost tabs that did not answer as alive", () => {
  const storage = memStorage();
  const ctl = controller(storage);
  ctl.markPopped(WS, "report");
  ctl.markPopped(WS, "preview");
  const returned = ctl.reconcile(WS, ["preview"]);
  assert.deepEqual(returned, ["report"]);
  assert.equal(ctl.isPopped(WS, "report"), false);
  assert.equal(ctl.isPopped(WS, "preview"), true);
});

test("reload with a live pop-out keeps it and drops only the dead one", () => {
  const storage = memStorage({
    [SESSION_STORAGE_KEY]: JSON.stringify({ [WS]: ["report", "preview"] }),
  });
  const ctl = controller(storage);
  const ping = ctl.beginReload(WS);
  assert.deepEqual(ping, { type: "ping", workspace: WS });
  ctl.noteAlive(WS, "report");
  const returned = ctl.finishReload(WS);
  assert.deepEqual(returned, ["preview"]);
  assert.equal(ctl.isPopped(WS, "report"), true);
  assert.equal(ctl.isPopped(WS, "preview"), false);
  assert.deepEqual(loadSessions(storage, WS), ["report"]);
});

test("pop-out reload is not killed by the opener closed hint", () => {
  const storage = memStorage();
  const win = fakeWindow();
  const ctl = controller(storage, () => win);
  ctl.popOut(WS, "report");
  ctl.noteClosedHint(WS, "report");
  assert.equal(win.closeCalls, 0);
  assert.equal(win.closed, false);
  ctl.noteAlive(WS, "report");
  assert.equal(ctl.confirmClosed(WS, "report"), false);
  assert.equal(ctl.isPopped(WS, "report"), true);
  assert.equal(win.closed, false);
});

test("a confirmed close docks the tab without calling handle.close", () => {
  const storage = memStorage();
  const win = fakeWindow();
  const ctl = controller(storage, () => win);
  ctl.popOut(WS, "report");
  win.closed = true;
  ctl.noteClosedHint(WS, "report");
  assert.equal(ctl.confirmClosed(WS, "report"), true);
  assert.equal(ctl.isPopped(WS, "report"), false);
  assert.equal(win.closeCalls, 0);
});

test("workspace-switch drop is a no-op when mode belongs to another workspace", () => {
  assert.equal(shouldDropMissingPopouts("/wiki/home", "/wiki/other"), false);
  assert.equal(shouldDropMissingPopouts(null, "/wiki/home"), false);
  assert.equal(shouldDropMissingPopouts("/wiki/home/", "/wiki/home"), true);
  assert.equal(shouldCloseRemovedPopout({
    modeWorkspace: "/wiki/other",
    boundWorkspace: "/wiki/home",
    tabPresent: false,
    workspaceMismatch: false,
  }), false);
  assert.equal(shouldCloseRemovedPopout({
    modeWorkspace: "/wiki/home",
    boundWorkspace: "/wiki/home",
    tabPresent: false,
    workspaceMismatch: false,
  }), true);

  const storage = memStorage();
  const win = fakeWindow();
  const ctl = controller(storage, () => win);
  ctl.popOut(OTHER, "custom-target");
  const skipped = ctl.dropMissingTabsForWorkspace(OTHER, WS, ["wiki", "agents"]);
  assert.deepEqual(skipped, []);
  assert.equal(ctl.isPopped(OTHER, "custom-target"), true);
  assert.equal(win.closed, false);
  const dropped = ctl.dropMissingTabsForWorkspace(OTHER, OTHER, ["wiki"]);
  assert.deepEqual(dropped, ["custom-target"]);
  assert.equal(ctl.isPopped(OTHER, "custom-target"), false);
  assert.equal(win.closed, true);
});

test("a tab removed while popped out is returned and its window is closed", () => {
  const storage = memStorage();
  const win = fakeWindow();
  const ctl = controller(storage, () => win);
  ctl.popOut(WS, "report");
  const removed = ctl.dropMissingTabs(WS, ["preview"]);
  assert.deepEqual(removed, ["report"]);
  assert.equal(ctl.isPopped(WS, "report"), false);
  assert.deepEqual(loadSessions(storage, WS), []);
  assert.equal(win.closed, true);
});

test("restoreSessions reloads persisted popped tab ids for the workspace", () => {
  const storage = memStorage({
    [SESSION_STORAGE_KEY]: JSON.stringify({ [WS]: ["report", "preview"] }),
  });
  const ctl = controller(storage);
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
  const ctl = controller(storage, () => { opens += 1; return win; });
  ctl.popOut(WS, "report");
  const again = ctl.popOut(WS, "report");
  assert.equal(again.ok, true);
  assert.equal(opens, 1);
  assert.equal(win.focused, 1);
});

test("rememberGeometry updates stored size after the pop-out moves or resizes", () => {
  const storage = memStorage();
  const ctl = controller(storage);
  ctl.rememberGeometry(WS, "report", { x: 100, y: 120, width: 50, height: 50 });
  const saved = loadGeometry(storage, WS, "report", [SCREEN]);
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

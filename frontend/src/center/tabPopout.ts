/**
 * Centre-tab pop-out: open a tab in a separate same-origin window,
 * remember per-workspace geometry, and return the tab when that
 * window closes. Geometry lives in localStorage — never in the
 * workspace git repo.
 */

export type WindowGeometry = {
  x: number;
  y: number;
  width: number;
  height: number;
};

export type ScreenBounds = {
  x: number;
  y: number;
  width: number;
  height: number;
};

export type StorageLike = {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem?(key: string): void;
};

export type OpenedWindow = {
  closed: boolean;
  focus?: () => void;
  close?: () => void;
};

export type OpenWindowFn = (
  url: string,
  name: string,
  features: string,
) => OpenedWindow | null;

export type PopoutBinding = {
  tabId: string;
  workspace: string;
};

export type PopoutMessage =
  | { type: "alive"; workspace: string; tabId: string }
  | { type: "ping"; workspace: string }
  | { type: "geometry"; workspace: string; tabId: string; geometry: WindowGeometry }
  | { type: "closed"; workspace: string; tabId: string }
  | { type: "return"; workspace: string; tabId: string }
  | { type: "focus"; workspace: string; tabId: string };

export const GEOMETRY_STORAGE_KEY = "sy.tab-popout.geometry";
export const SESSION_STORAGE_KEY = "sy.tab-popout.sessions";
export const CHANNEL_NAME = "sy.tab-popout";
export const POPOUT_QUERY_FLAG = "sy_popout";
export const POPOUT_TAB_PARAM = "tab";
export const POPOUT_WS_PARAM = "ws";

export const MIN_POPOUT_WIDTH = 320;
export const MIN_POPOUT_HEIGHT = 240;
export const MAX_POPOUT_WIDTH = 4096;
export const MAX_POPOUT_HEIGHT = 4096;
export const DEFAULT_POPOUT_GEOMETRY: WindowGeometry = {
  x: 80,
  y: 80,
  width: 960,
  height: 720,
};
export const FALLBACK_SCREEN: ScreenBounds = {
  x: 0,
  y: 0,
  width: 1280,
  height: 800,
};

const VISIBLE_STRIP = 48;

let warnedRead = false;
let warnedWrite = false;

export function workspaceKey(path?: string | null): string {
  return (path || "").replace(/\/+$/, "");
}

export function modeMatchesWorkspace(
  modeWorkspace?: string | null,
  activeWorkspace?: string | null,
): boolean {
  const modeKey = workspaceKey(modeWorkspace);
  const activeKey = workspaceKey(activeWorkspace);
  return modeKey.length > 0 && modeKey === activeKey;
}

/** Drop missing pop-outs only when the tab list belongs to the active workspace. */
export function shouldDropMissingPopouts(
  modeWorkspace?: string | null,
  activeWorkspace?: string | null,
): boolean {
  return modeMatchesWorkspace(modeWorkspace, activeWorkspace);
}

/** A pop-out may close itself only after mode for its bound workspace has settled. */
export function shouldCloseRemovedPopout(opts: {
  modeWorkspace?: string | null;
  boundWorkspace: string;
  tabPresent: boolean;
  workspaceMismatch: boolean;
}): boolean {
  if (opts.workspaceMismatch || opts.tabPresent) return false;
  return modeMatchesWorkspace(opts.modeWorkspace, opts.boundWorkspace);
}

export function tabSessionKey(workspace: string, tabId: string): string {
  return `${workspaceKey(workspace)}\0${tabId}`;
}

export function popoutWindowName(workspace: string, tabId: string): string {
  return `sy-popout:${workspaceKey(workspace)}:${tabId}`;
}

function asFiniteNumber(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim() !== "") {
    const n = Number(value);
    if (Number.isFinite(n)) return n;
  }
  return null;
}

export function parseGeometry(raw: unknown): WindowGeometry | null {
  if (!raw || typeof raw !== "object") return null;
  const rec = raw as Record<string, unknown>;
  const x = asFiniteNumber(rec.x);
  const y = asFiniteNumber(rec.y);
  const width = asFiniteNumber(rec.width);
  const height = asFiniteNumber(rec.height);
  if (x === null || y === null || width === null || height === null) return null;
  return { x, y, width, height };
}

export function geometryEquals(a: WindowGeometry, b: WindowGeometry): boolean {
  return a.x === b.x && a.y === b.y && a.width === b.width && a.height === b.height;
}

export function normalizeScreen(screen?: Partial<ScreenBounds> | null): ScreenBounds {
  const x = asFiniteNumber(screen?.x) ?? FALLBACK_SCREEN.x;
  const y = asFiniteNumber(screen?.y) ?? FALLBACK_SCREEN.y;
  const width = Math.max(MIN_POPOUT_WIDTH, asFiniteNumber(screen?.width) ?? FALLBACK_SCREEN.width);
  const height = Math.max(MIN_POPOUT_HEIGHT, asFiniteNumber(screen?.height) ?? FALLBACK_SCREEN.height);
  return { x, y, width, height };
}

export function normalizeScreens(
  screens?: ScreenBounds | ScreenBounds[] | null,
): ScreenBounds[] | null {
  if (!screens) return null;
  const list = Array.isArray(screens) ? screens : [screens];
  const out = list.map((screen) => normalizeScreen(screen));
  return out.length > 0 ? out : null;
}

function sizeCap(screens: ScreenBounds[] | null): { width: number; height: number } {
  if (!screens || screens.length === 0) {
    return { width: MAX_POPOUT_WIDTH, height: MAX_POPOUT_HEIGHT };
  }
  return {
    width: Math.min(MAX_POPOUT_WIDTH, Math.max(...screens.map((s) => s.width))),
    height: Math.min(MAX_POPOUT_HEIGHT, Math.max(...screens.map((s) => s.height))),
  };
}

function overlapsScreen(geo: WindowGeometry, screen: ScreenBounds): boolean {
  const visibleX = geo.x < screen.x + screen.width - VISIBLE_STRIP
    && geo.x + geo.width > screen.x + VISIBLE_STRIP;
  const visibleY = geo.y < screen.y + screen.height - VISIBLE_STRIP
    && geo.y + geo.height > screen.y + VISIBLE_STRIP;
  return visibleX && visibleY;
}

/**
 * Clamp size to sane minima and maxima. Position is kept, including
 * coordinates on a connected secondary monitor. When the connected
 * screen list is known and the rectangle sits on none of them, fall
 * back to the default position.
 */
export function clampGeometry(
  geo: WindowGeometry,
  screens?: ScreenBounds | ScreenBounds[] | null,
): WindowGeometry {
  const known = normalizeScreens(screens);
  const cap = sizeCap(known);
  const width = Math.min(cap.width, Math.max(MIN_POPOUT_WIDTH, Math.round(geo.width)));
  const height = Math.min(cap.height, Math.max(MIN_POPOUT_HEIGHT, Math.round(geo.height)));
  let x = Math.round(geo.x);
  let y = Math.round(geo.y);
  if (known && !known.some((screen) => overlapsScreen({ x, y, width, height }, screen))) {
    x = DEFAULT_POPOUT_GEOMETRY.x;
    y = DEFAULT_POPOUT_GEOMETRY.y;
  }
  return { x, y, width, height };
}

export function sanitizeGeometry(
  raw: unknown,
  screens?: ScreenBounds | ScreenBounds[] | null,
): WindowGeometry {
  return clampGeometry(parseGeometry(raw) ?? DEFAULT_POPOUT_GEOMETRY, screens);
}

function readJson(storage: StorageLike, key: string): unknown {
  try {
    const raw = storage.getItem(key);
    if (!raw) return null;
    return JSON.parse(raw) as unknown;
  } catch (err) {
    if (!warnedRead) {
      warnedRead = true;
      console.warn("switchbay tab pop-out: could not read localStorage", err);
    }
    return null;
  }
}

function writeJson(storage: StorageLike, key: string, value: unknown): void {
  try {
    storage.setItem(key, JSON.stringify(value));
  } catch (err) {
    if (!warnedWrite) {
      warnedWrite = true;
      console.warn("switchbay tab pop-out: could not write localStorage", err);
    }
  }
}

type GeometryStore = Record<string, Record<string, WindowGeometry>>;
type SessionStore = Record<string, string[]>;

export function readGeometryStore(storage: StorageLike): GeometryStore {
  const raw = readJson(storage, GEOMETRY_STORAGE_KEY);
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
  const out: GeometryStore = {};
  for (const [ws, tabs] of Object.entries(raw as Record<string, unknown>)) {
    const key = workspaceKey(ws);
    if (!key || !tabs || typeof tabs !== "object" || Array.isArray(tabs)) continue;
    const row: Record<string, WindowGeometry> = {};
    for (const [tabId, geo] of Object.entries(tabs as Record<string, unknown>)) {
      const parsed = parseGeometry(geo);
      if (tabId && parsed) row[tabId] = parsed;
    }
    if (Object.keys(row).length > 0) out[key] = row;
  }
  return out;
}

export function loadGeometry(
  storage: StorageLike,
  workspace: string,
  tabId: string,
  screens?: ScreenBounds | ScreenBounds[] | null,
): WindowGeometry {
  const store = readGeometryStore(storage);
  const saved = store[workspaceKey(workspace)]?.[tabId];
  return sanitizeGeometry(saved ?? DEFAULT_POPOUT_GEOMETRY, screens);
}

export function saveGeometry(
  storage: StorageLike,
  workspace: string,
  tabId: string,
  geo: WindowGeometry,
  screens?: ScreenBounds | ScreenBounds[] | null,
): WindowGeometry {
  const key = workspaceKey(workspace);
  const clamped = clampGeometry(geo, screens);
  if (!key || !tabId) return clamped;
  const store = readGeometryStore(storage);
  const existing = store[key]?.[tabId];
  if (existing && geometryEquals(existing, clamped)) return clamped;
  const row = { ...(store[key] ?? {}) };
  row[tabId] = clamped;
  store[key] = row;
  writeJson(storage, GEOMETRY_STORAGE_KEY, store);
  return clamped;
}

export function readSessionStore(storage: StorageLike): SessionStore {
  const raw = readJson(storage, SESSION_STORAGE_KEY);
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
  const out: SessionStore = {};
  for (const [ws, tabs] of Object.entries(raw as Record<string, unknown>)) {
    const key = workspaceKey(ws);
    if (!key || !Array.isArray(tabs)) continue;
    const ids = tabs.filter((id): id is string => typeof id === "string" && id.length > 0);
    if (ids.length > 0) out[key] = [...new Set(ids)];
  }
  return out;
}

export function loadSessions(storage: StorageLike, workspace: string): string[] {
  return readSessionStore(storage)[workspaceKey(workspace)] ?? [];
}

export function saveSessions(
  storage: StorageLike,
  workspace: string,
  tabIds: Iterable<string>,
): void {
  const key = workspaceKey(workspace);
  if (!key) return;
  const store = readSessionStore(storage);
  const ids = [...new Set([...tabIds].filter((id) => id.length > 0))];
  if (ids.length === 0) delete store[key];
  else store[key] = ids;
  writeJson(storage, SESSION_STORAGE_KEY, store);
}

export function parsePopoutSearch(search: string): PopoutBinding | null {
  const params = new URLSearchParams(search.startsWith("?") ? search.slice(1) : search);
  if (params.get(POPOUT_QUERY_FLAG) !== "1") return null;
  const tabId = (params.get(POPOUT_TAB_PARAM) || "").trim();
  const workspace = workspaceKey(params.get(POPOUT_WS_PARAM));
  if (!tabId || !workspace) return null;
  return { tabId, workspace };
}

export function buildPopoutUrl(
  origin: string,
  tabId: string,
  workspace: string,
): string {
  const url = new URL(origin.endsWith("/") ? origin : `${origin}/`);
  url.searchParams.set(POPOUT_QUERY_FLAG, "1");
  url.searchParams.set(POPOUT_TAB_PARAM, tabId);
  url.searchParams.set(POPOUT_WS_PARAM, workspaceKey(workspace));
  return url.toString();
}

export function windowFeatures(geo: WindowGeometry): string {
  return [
    "popup=yes",
    `width=${geo.width}`,
    `height=${geo.height}`,
    `left=${geo.x}`,
    `top=${geo.y}`,
  ].join(",");
}

export function isPopupBlocked(win: OpenedWindow | null | undefined): boolean {
  return win == null || win.closed === true;
}

export function screensFromDetails(details: {
  screens?: Array<{
    availLeft?: number;
    availTop?: number;
    left?: number;
    top?: number;
    availWidth?: number;
    availHeight?: number;
    width?: number;
    height?: number;
  }>;
} | null | undefined): ScreenBounds[] | null {
  if (!details?.screens || details.screens.length === 0) return null;
  return details.screens.map((screen) => normalizeScreen({
    x: screen.availLeft ?? screen.left ?? 0,
    y: screen.availTop ?? screen.top ?? 0,
    width: screen.availWidth ?? screen.width,
    height: screen.availHeight ?? screen.height,
  }));
}

export function readWindowGeometry(view: {
  screenX?: number;
  screenY?: number;
  screenLeft?: number;
  screenTop?: number;
  outerWidth?: number;
  outerHeight?: number;
  innerWidth?: number;
  innerHeight?: number;
}): WindowGeometry {
  return {
    x: view.screenX ?? view.screenLeft ?? 0,
    y: view.screenY ?? view.screenTop ?? 0,
    width: view.innerWidth || DEFAULT_POPOUT_GEOMETRY.width,
    height: view.innerHeight || DEFAULT_POPOUT_GEOMETRY.height,
  };
}

export function neighborTabId(
  tabIds: string[],
  poppedId: string,
  currentActive: string | null,
): string | null {
  const remaining = tabIds.filter((id) => id !== poppedId);
  if (remaining.length === 0) return null;
  if (currentActive && currentActive !== poppedId && remaining.includes(currentActive)) {
    return currentActive;
  }
  const idx = tabIds.indexOf(poppedId);
  const after = tabIds.slice(idx + 1).find((id) => remaining.includes(id));
  if (after) return after;
  const before = [...tabIds.slice(0, Math.max(0, idx))].reverse().find((id) => remaining.includes(id));
  return before ?? remaining[0] ?? null;
}

export function parsePopoutMessage(raw: unknown): PopoutMessage | null {
  if (!raw || typeof raw !== "object") return null;
  const rec = raw as Record<string, unknown>;
  const type = rec.type;
  const workspace = typeof rec.workspace === "string" ? workspaceKey(rec.workspace) : "";
  if (!workspace) return null;
  if (type === "ping") return { type: "ping", workspace };
  const tabId = typeof rec.tabId === "string" ? rec.tabId.trim() : "";
  if (!tabId) return null;
  if (type === "alive" || type === "closed" || type === "return" || type === "focus") {
    return { type, workspace, tabId };
  }
  if (type === "geometry") {
    const geometry = parseGeometry(rec.geometry);
    if (!geometry) return null;
    return { type: "geometry", workspace, tabId, geometry };
  }
  return null;
}

export type PopOutResult =
  | { ok: true; tabId: string; geometry: WindowGeometry }
  | { ok: false; blocked: boolean; tabId: string; notice: string };

export const POPUP_BLOCKED_NOTICE =
  "The browser blocked the pop-out window. Allow pop-ups for Switch Bay, then try Pop out again.";
export const POPOUT_MISSING_ID_NOTICE =
  "Pop out needs a workspace and a tab.";

type PendingClose = { aliveAfter: boolean };

/**
 * In-memory pop-out controller. Ping, reload reconciliation, closed
 * confirmation, and missing-tab cleanup live here so Node tests can
 * cover the lifecycle without a browser.
 */
export class TabPopoutController {
  private popped = new Map<string, Set<string>>();
  private handles = new Map<string, OpenedWindow>();
  private alive = new Map<string, Set<string>>();
  private pendingClose = new Map<string, PendingClose>();
  blockedNotice: string | null = null;
  private storage: StorageLike;
  private openWindow: OpenWindowFn;
  private getScreens: () => ScreenBounds[] | null;
  private origin: string;

  constructor(
    storage: StorageLike,
    openWindow: OpenWindowFn,
    getScreens: () => ScreenBounds[] | null,
    origin: string,
  ) {
    this.storage = storage;
    this.openWindow = openWindow;
    this.getScreens = getScreens;
    this.origin = origin;
  }

  poppedIds(workspace: string): string[] {
    return [...(this.popped.get(workspaceKey(workspace)) ?? [])];
  }

  isPopped(workspace: string, tabId: string): boolean {
    return this.popped.get(workspaceKey(workspace))?.has(tabId) ?? false;
  }

  restoreSessions(workspace: string): string[] {
    const ids = loadSessions(this.storage, workspace);
    const key = workspaceKey(workspace);
    if (!key) return [];
    this.popped.set(key, new Set(ids));
    return ids;
  }

  beginReload(workspace: string): PopoutMessage | null {
    const key = workspaceKey(workspace);
    if (!key) return null;
    this.restoreSessions(key);
    this.alive.set(key, new Set());
    return { type: "ping", workspace: key };
  }

  noteAlive(workspace: string, tabId: string): void {
    const key = workspaceKey(workspace);
    if (!key || !tabId) return;
    const live = this.alive.get(key) ?? new Set<string>();
    live.add(tabId);
    this.alive.set(key, live);
    const pending = this.pendingClose.get(tabSessionKey(key, tabId));
    if (pending) pending.aliveAfter = true;
    this.markPopped(key, tabId);
  }

  finishReload(workspace: string): string[] {
    const key = workspaceKey(workspace);
    if (!key) return [];
    return this.reconcile(key, this.alive.get(key) ?? []);
  }

  popOut(workspace: string, tabId: string): PopOutResult {
    const key = workspaceKey(workspace);
    this.blockedNotice = null;
    if (!key || !tabId) {
      this.blockedNotice = POPOUT_MISSING_ID_NOTICE;
      return { ok: false, blocked: false, tabId, notice: POPOUT_MISSING_ID_NOTICE };
    }
    if (this.isPopped(key, tabId)) {
      this.focus(key, tabId);
      return {
        ok: true,
        tabId,
        geometry: loadGeometry(this.storage, key, tabId, this.getScreens()),
      };
    }
    const geometry = loadGeometry(this.storage, key, tabId, this.getScreens());
    const url = buildPopoutUrl(this.origin, tabId, key);
    let win: OpenedWindow | null = null;
    try {
      win = this.openWindow(url, popoutWindowName(key, tabId), windowFeatures(geometry));
    } catch {
      win = null;
    }
    if (isPopupBlocked(win)) {
      this.blockedNotice = POPUP_BLOCKED_NOTICE;
      return { ok: false, blocked: true, tabId, notice: POPUP_BLOCKED_NOTICE };
    }
    this.markPopped(key, tabId, win);
    return { ok: true, tabId, geometry };
  }

  markPopped(workspace: string, tabId: string, handle?: OpenedWindow | null): void {
    const key = workspaceKey(workspace);
    if (!key || !tabId) return;
    const set = this.popped.get(key) ?? new Set<string>();
    set.add(tabId);
    this.popped.set(key, set);
    if (handle) this.handles.set(tabSessionKey(key, tabId), handle);
    saveSessions(this.storage, key, set);
    this.blockedNotice = null;
  }

  /** User-requested return: close the window and dock the tab. */
  returnTab(workspace: string, tabId: string, geometry?: WindowGeometry | null): void {
    this.dockTab(workspace, tabId, geometry, true);
  }

  /** Dock without closing — used when the window is already gone or reloading. */
  dockTab(
    workspace: string,
    tabId: string,
    geometry?: WindowGeometry | null,
    closeWindow = false,
  ): void {
    const key = workspaceKey(workspace);
    if (!key || !tabId) return;
    if (geometry) saveGeometry(this.storage, key, tabId, geometry, this.getScreens());
    const session = tabSessionKey(key, tabId);
    const handle = this.handles.get(session);
    if (closeWindow) {
      try { handle?.close?.(); } catch { /* already gone */ }
    }
    this.handles.delete(session);
    this.pendingClose.delete(session);
    const set = this.popped.get(key);
    if (set) {
      set.delete(tabId);
      if (set.size === 0) this.popped.delete(key);
      saveSessions(this.storage, key, set);
    }
  }

  focus(workspace: string, tabId: string): boolean {
    const key = workspaceKey(workspace);
    const session = tabSessionKey(key, tabId);
    let handle = this.handles.get(session) ?? null;
    if (!handle || handle.closed) {
      try {
        handle = this.openWindow("", popoutWindowName(key, tabId), "");
      } catch {
        handle = null;
      }
      if (handle && !handle.closed) this.handles.set(session, handle);
    }
    if (!handle || handle.closed) return false;
    try { handle.focus?.(); } catch { /* ignore */ }
    return true;
  }

  rememberGeometry(
    workspace: string,
    tabId: string,
    geo: WindowGeometry,
  ): WindowGeometry {
    return saveGeometry(this.storage, workspace, tabId, geo, this.getScreens());
  }

  /**
   * Drop popped-out tabs whose windows are gone. `liveTabIds` comes
   * from BroadcastChannel pings when the opener no longer holds a
   * handle (main-window reload).
   */
  reconcile(workspace: string, liveTabIds: Iterable<string>): string[] {
    const key = workspaceKey(workspace);
    const set = this.popped.get(key);
    if (!set || set.size === 0) return [];
    const live = new Set(liveTabIds);
    const returned: string[] = [];
    for (const tabId of [...set]) {
      const handle = this.handles.get(tabSessionKey(key, tabId));
      const handleAlive = handle != null && handle.closed !== true;
      if (handleAlive || live.has(tabId)) continue;
      this.dockTab(key, tabId, null, false);
      returned.push(tabId);
    }
    return returned;
  }

  /** Incoming `closed` is only a hint; do not close the opener handle. */
  noteClosedHint(workspace: string, tabId: string): void {
    const key = workspaceKey(workspace);
    if (!key || !tabId || !this.isPopped(key, tabId)) return;
    this.pendingClose.set(tabSessionKey(key, tabId), { aliveAfter: false });
  }

  /**
   * After a grace period, dock only if the window is actually gone.
   * A reloading pop-out re-announces alive and keeps its handle open.
   */
  confirmClosed(workspace: string, tabId: string): boolean {
    const key = workspaceKey(workspace);
    const session = tabSessionKey(key, tabId);
    const pending = this.pendingClose.get(session);
    if (!pending) return false;
    const handle = this.handles.get(session);
    if (pending.aliveAfter || (handle != null && handle.closed !== true)) {
      this.pendingClose.delete(session);
      return false;
    }
    this.dockTab(key, tabId, null, false);
    return true;
  }

  /** Return tabs whose opener-held window handle reports closed. */
  handleClosed(workspace: string): string[] {
    const key = workspaceKey(workspace);
    const returned: string[] = [];
    for (const tabId of this.poppedIds(key)) {
      const handle = this.handles.get(tabSessionKey(key, tabId));
      if (handle && handle.closed === true) {
        this.dockTab(key, tabId, null, false);
        returned.push(tabId);
      }
    }
    return returned;
  }

  /** Drop popped tabs that are no longer in the workspace tab set. */
  dropMissingTabs(workspace: string, existingTabIds: Iterable<string>): string[] {
    const key = workspaceKey(workspace);
    const existing = new Set(existingTabIds);
    const removed: string[] = [];
    for (const tabId of this.poppedIds(key)) {
      if (existing.has(tabId)) continue;
      this.returnTab(key, tabId);
      removed.push(tabId);
    }
    return removed;
  }

  /**
   * Same as dropMissingTabs, but a no-op when the tab list came from a
   * different workspace than the one currently active.
   */
  dropMissingTabsForWorkspace(
    activeWorkspace: string,
    modeWorkspace: string | null,
    existingTabIds: Iterable<string>,
  ): string[] {
    if (!shouldDropMissingPopouts(modeWorkspace, activeWorkspace)) return [];
    return this.dropMissingTabs(activeWorkspace, existingTabIds);
  }
}

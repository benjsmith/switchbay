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

export function workspaceKey(path?: string | null): string {
  return (path || "").replace(/\/+$/, "");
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

export function normalizeScreen(screen?: Partial<ScreenBounds> | null): ScreenBounds {
  const x = asFiniteNumber(screen?.x) ?? FALLBACK_SCREEN.x;
  const y = asFiniteNumber(screen?.y) ?? FALLBACK_SCREEN.y;
  const width = Math.max(MIN_POPOUT_WIDTH, asFiniteNumber(screen?.width) ?? FALLBACK_SCREEN.width);
  const height = Math.max(MIN_POPOUT_HEIGHT, asFiniteNumber(screen?.height) ?? FALLBACK_SCREEN.height);
  return { x, y, width, height };
}

/**
 * Clamp size to sane minima and the current screen, then slide the
 * origin so a disconnected external monitor cannot reopen the window
 * off-screen.
 */
export function clampGeometry(
  geo: WindowGeometry,
  screen?: Partial<ScreenBounds> | null,
): WindowGeometry {
  const bounds = normalizeScreen(screen);
  const width = Math.min(
    bounds.width,
    Math.max(MIN_POPOUT_WIDTH, Math.round(geo.width)),
  );
  const height = Math.min(
    bounds.height,
    Math.max(MIN_POPOUT_HEIGHT, Math.round(geo.height)),
  );
  let x = Math.round(geo.x);
  let y = Math.round(geo.y);

  const offLeft = x + width < bounds.x + VISIBLE_STRIP;
  const offRight = x > bounds.x + bounds.width - VISIBLE_STRIP;
  const offTop = y + height < bounds.y + VISIBLE_STRIP;
  const offBottom = y > bounds.y + bounds.height - VISIBLE_STRIP;
  if (offLeft || offRight) x = bounds.x + Math.max(0, Math.round((bounds.width - width) / 2));
  if (offTop || offBottom) y = bounds.y + Math.max(0, Math.round((bounds.height - height) / 2));

  const maxX = bounds.x + Math.max(0, bounds.width - width);
  const maxY = bounds.y + Math.max(0, bounds.height - height);
  x = Math.min(Math.max(x, bounds.x), maxX);
  y = Math.min(Math.max(y, bounds.y), maxY);
  return { x, y, width, height };
}

export function sanitizeGeometry(
  raw: unknown,
  screen?: Partial<ScreenBounds> | null,
): WindowGeometry {
  return clampGeometry(parseGeometry(raw) ?? DEFAULT_POPOUT_GEOMETRY, screen);
}

function readJson(storage: StorageLike, key: string): unknown {
  try {
    const raw = storage.getItem(key);
    if (!raw) return null;
    return JSON.parse(raw) as unknown;
  } catch {
    return null;
  }
}

function writeJson(storage: StorageLike, key: string, value: unknown): void {
  try {
    storage.setItem(key, JSON.stringify(value));
  } catch {
    /* quota / private mode — geometry is best-effort */
  }
}

type GeometryStore = Record<string, Record<string, WindowGeometry>>;
type SessionStore = Record<string, string[]>;

export function readGeometryStore(storage: StorageLike): GeometryStore {
  const raw = readJson(storage, GEOMETRY_STORAGE_KEY);
  if (!raw || typeof raw !== "object") return {};
  const out: GeometryStore = {};
  for (const [ws, tabs] of Object.entries(raw as Record<string, unknown>)) {
    const key = workspaceKey(ws);
    if (!key || !tabs || typeof tabs !== "object") continue;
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
  screen?: Partial<ScreenBounds> | null,
): WindowGeometry {
  const store = readGeometryStore(storage);
  const saved = store[workspaceKey(workspace)]?.[tabId];
  return sanitizeGeometry(saved ?? DEFAULT_POPOUT_GEOMETRY, screen);
}

export function saveGeometry(
  storage: StorageLike,
  workspace: string,
  tabId: string,
  geo: WindowGeometry,
  screen?: Partial<ScreenBounds> | null,
): WindowGeometry {
  const key = workspaceKey(workspace);
  const clamped = clampGeometry(geo, screen);
  if (!key || !tabId) return clamped;
  const store = readGeometryStore(storage);
  const row = { ...(store[key] ?? {}) };
  row[tabId] = clamped;
  store[key] = row;
  writeJson(storage, GEOMETRY_STORAGE_KEY, store);
  return clamped;
}

export function readSessionStore(storage: StorageLike): SessionStore {
  const raw = readJson(storage, SESSION_STORAGE_KEY);
  if (!raw || typeof raw !== "object") return {};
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

export function readScreenBounds(view?: {
  screen?: {
    availLeft?: number;
    availTop?: number;
    availWidth?: number;
    availHeight?: number;
    width?: number;
    height?: number;
  };
} | null): ScreenBounds {
  const scr = view?.screen;
  if (!scr) return { ...FALLBACK_SCREEN };
  return normalizeScreen({
    x: scr.availLeft ?? 0,
    y: scr.availTop ?? 0,
    width: scr.availWidth ?? scr.width,
    height: scr.availHeight ?? scr.height,
  });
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
    width: view.outerWidth || view.innerWidth || DEFAULT_POPOUT_GEOMETRY.width,
    height: view.outerHeight || view.innerHeight || DEFAULT_POPOUT_GEOMETRY.height,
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

export type PopOutResult =
  | { ok: true; tabId: string; geometry: WindowGeometry }
  | { ok: false; blocked: true; tabId: string; notice: string };

export const POPUP_BLOCKED_NOTICE =
  "The browser blocked the pop-out window. Allow pop-ups for Switch Bay, then try Pop out again.";

/**
 * In-memory pop-out controller. The React hook owns window handles
 * and BroadcastChannel; this class owns state transitions, geometry,
 * and popup-blocked fallback so Node tests can cover them without a
 * browser.
 */
export class TabPopoutController {
  private popped = new Map<string, Set<string>>();
  private handles = new Map<string, OpenedWindow>();
  blockedNotice: string | null = null;
  private storage: StorageLike;
  private openWindow: OpenWindowFn;
  private getScreen: () => ScreenBounds;
  private origin: string;

  constructor(
    storage: StorageLike,
    openWindow: OpenWindowFn,
    getScreen: () => ScreenBounds,
    origin: string,
  ) {
    this.storage = storage;
    this.openWindow = openWindow;
    this.getScreen = getScreen;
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

  popOut(workspace: string, tabId: string): PopOutResult {
    const key = workspaceKey(workspace);
    this.blockedNotice = null;
    if (!key || !tabId) {
      this.blockedNotice = POPUP_BLOCKED_NOTICE;
      return { ok: false, blocked: true, tabId, notice: POPUP_BLOCKED_NOTICE };
    }
    if (this.isPopped(key, tabId)) {
      this.focus(key, tabId);
      return {
        ok: true,
        tabId,
        geometry: loadGeometry(this.storage, key, tabId, this.getScreen()),
      };
    }
    const geometry = loadGeometry(this.storage, key, tabId, this.getScreen());
    const url = buildPopoutUrl(this.origin, tabId, key);
    const win = this.openWindow(url, popoutWindowName(key, tabId), windowFeatures(geometry));
    if (isPopupBlocked(win)) {
      this.blockedNotice = POPUP_BLOCKED_NOTICE;
      return { ok: false, blocked: true, tabId, notice: POPUP_BLOCKED_NOTICE };
    }
    this.markPopped(key, tabId, win!);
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

  returnTab(workspace: string, tabId: string, geometry?: WindowGeometry | null): void {
    const key = workspaceKey(workspace);
    if (!key || !tabId) return;
    if (geometry) saveGeometry(this.storage, key, tabId, geometry, this.getScreen());
    const handle = this.handles.get(tabSessionKey(key, tabId));
    try { handle?.close?.(); } catch { /* already gone */ }
    this.handles.delete(tabSessionKey(key, tabId));
    const set = this.popped.get(key);
    if (set) {
      set.delete(tabId);
      if (set.size === 0) this.popped.delete(key);
      saveSessions(this.storage, key, set);
    }
  }

  focus(workspace: string, tabId: string): boolean {
    const handle = this.handles.get(tabSessionKey(workspace, tabId));
    if (!handle || handle.closed) return false;
    try { handle.focus?.(); } catch { /* ignore */ }
    return true;
  }

  rememberGeometry(
    workspace: string,
    tabId: string,
    geo: WindowGeometry,
  ): WindowGeometry {
    return saveGeometry(this.storage, workspace, tabId, geo, this.getScreen());
  }

  /**
   * Drop popped-out tabs whose windows are gone. `liveTabIds` comes
   * from BroadcastChannel pings when the opener no longer holds a
   * handle (main-window reload). Handle.closed covers the common case.
   */
  reconcile(workspace: string, liveTabIds?: Iterable<string> | null): string[] {
    const key = workspaceKey(workspace);
    const set = this.popped.get(key);
    if (!set || set.size === 0) return [];
    const live = liveTabIds ? new Set(liveTabIds) : null;
    const returned: string[] = [];
    for (const tabId of [...set]) {
      const handle = this.handles.get(tabSessionKey(key, tabId));
      const handleAlive = handle != null && handle.closed !== true;
      const pingAlive = live ? live.has(tabId) : false;
      if (handleAlive || pingAlive) continue;
      if (!handle && live === null) continue;
      this.returnTab(key, tabId);
      returned.push(tabId);
    }
    return returned;
  }

  /** Return tabs whose opener-held window handle reports closed. */
  handleClosed(workspace: string): string[] {
    const key = workspaceKey(workspace);
    const returned: string[] = [];
    for (const tabId of this.poppedIds(key)) {
      const handle = this.handles.get(tabSessionKey(key, tabId));
      if (handle && handle.closed === true) {
        this.returnTab(key, tabId);
        returned.push(tabId);
      }
    }
    return returned;
  }
}

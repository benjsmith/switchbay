import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  CHANNEL_NAME,
  TabPopoutController,
  geometryEquals,
  parsePopoutMessage,
  parsePopoutSearch,
  readWindowGeometry,
  saveGeometry,
  screensFromDetails,
  workspaceKey,
  type PopoutBinding,
  type PopoutMessage,
  type ScreenBounds,
  type WindowGeometry,
} from "./tabPopout";

const PING_WAIT_MS = 1200;
const CLOSED_POLL_MS = 400;
const CLOSED_GRACE_MS = 800;
const GEOMETRY_DEBOUNCE_MS = 250;
const GEOMETRY_POLL_MS = 500;

let screensCache: ScreenBounds[] | null = null;

function browserStorage(): Storage {
  return window.localStorage;
}

function openBrowserWindow(url: string, name: string, features: string): Window | null {
  try {
    return window.open(url, name, features);
  } catch {
    return null;
  }
}

function post(channel: BroadcastChannel | null, msg: PopoutMessage): void {
  try { channel?.postMessage(msg); } catch { /* channel closed */ }
}

async function windowManagementGranted(): Promise<boolean> {
  try {
    const permissions = navigator.permissions;
    if (!permissions?.query) return false;
    const status = await permissions.query({ name: "window-management" as PermissionName });
    return status.state === "granted";
  } catch {
    return false;
  }
}

async function refreshConnectedScreens(): Promise<void> {
  const view = window as Window & {
    getScreenDetails?: () => Promise<{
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
    }>;
  };
  if (typeof view.getScreenDetails !== "function") {
    screensCache = null;
    return;
  }
  if (!(await windowManagementGranted())) {
    screensCache = null;
    return;
  }
  try {
    screensCache = screensFromDetails(await view.getScreenDetails());
  } catch {
    screensCache = null;
  }
}

export function currentPopoutBinding(): PopoutBinding | null {
  if (typeof window === "undefined") return null;
  return parsePopoutSearch(window.location.search);
}

export function useMainTabPopout(workspace: string) {
  const workspaceRef = useRef(workspace);
  workspaceRef.current = workspace;
  const [poppedIds, setPoppedIds] = useState<string[]>([]);
  const [blockedNotice, setBlockedNotice] = useState<string | null>(null);
  const channelRef = useRef<BroadcastChannel | null>(null);
  const controller = useMemo(
    () => new TabPopoutController(
      typeof window === "undefined"
        ? { getItem: () => null, setItem: () => undefined }
        : browserStorage(),
      openBrowserWindow,
      () => screensCache,
      typeof window === "undefined" ? "http://127.0.0.1:8765" : window.location.origin,
    ),
    [],
  );

  const sync = useCallback(() => {
    setPoppedIds(controller.poppedIds(workspaceRef.current));
    setBlockedNotice(controller.blockedNotice);
  }, [controller]);

  const ensureChannel = useCallback(() => {
    if (channelRef.current) return channelRef.current;
    try {
      channelRef.current = new BroadcastChannel(CHANNEL_NAME);
    } catch {
      channelRef.current = null;
    }
    return channelRef.current;
  }, []);

  useEffect(() => {
    void refreshConnectedScreens();
    const channel = ensureChannel();
    const graceTimers = new Set<number>();
    const onMessage = (ev: MessageEvent<unknown>) => {
      const msg = parsePopoutMessage(ev.data);
      if (!msg) return;
      const ws = workspaceKey(workspaceRef.current);
      if (workspaceKey(msg.workspace) !== ws) return;
      if (msg.type === "alive") {
        controller.noteAlive(ws, msg.tabId);
        sync();
        return;
      }
      if (msg.type === "closed") {
        controller.noteClosedHint(ws, msg.tabId);
        post(channel, { type: "ping", workspace: ws });
        const timer = window.setTimeout(() => {
          graceTimers.delete(timer);
          controller.confirmClosed(ws, msg.tabId);
          sync();
        }, CLOSED_GRACE_MS);
        graceTimers.add(timer);
        return;
      }
      if (msg.type === "geometry") {
        controller.rememberGeometry(ws, msg.tabId, msg.geometry);
      }
    };
    channel?.addEventListener("message", onMessage);

    const key = workspaceKey(workspace);
    let pingTimer: number | null = null;
    if (key) {
      const ping = controller.beginReload(key);
      sync();
      if (ping) post(channel, ping);
      pingTimer = window.setTimeout(() => {
        controller.finishReload(key);
        sync();
      }, PING_WAIT_MS);
    } else {
      setPoppedIds([]);
    }

    const poll = window.setInterval(() => {
      const ws = workspaceKey(workspaceRef.current);
      if (!ws) return;
      const returned = controller.handleClosed(ws);
      if (returned.length > 0) sync();
    }, CLOSED_POLL_MS);

    return () => {
      if (pingTimer != null) window.clearTimeout(pingTimer);
      for (const timer of graceTimers) window.clearTimeout(timer);
      graceTimers.clear();
      window.clearInterval(poll);
      channel?.removeEventListener("message", onMessage);
    };
  }, [workspace, controller, sync, ensureChannel]);

  useEffect(() => {
    return () => {
      channelRef.current?.close();
      channelRef.current = null;
    };
  }, []);

  const popOut = useCallback((tabId: string) => {
    void refreshConnectedScreens();
    const result = controller.popOut(workspaceRef.current, tabId);
    sync();
    return result;
  }, [controller, sync]);

  const returnTab = useCallback((tabId: string) => {
    const ws = workspaceKey(workspaceRef.current);
    post(ensureChannel(), { type: "return", workspace: ws, tabId });
    controller.returnTab(ws, tabId);
    sync();
  }, [controller, sync, ensureChannel]);

  const focusTab = useCallback((tabId: string) => {
    const ws = workspaceKey(workspaceRef.current);
    if (controller.focus(ws, tabId)) return true;
    post(ensureChannel(), { type: "focus", workspace: ws, tabId });
    return false;
  }, [controller, ensureChannel]);

  const dropMissingTabs = useCallback((existingTabIds: string[], modeWorkspace: string | null) => {
    const ws = workspaceKey(workspaceRef.current);
    if (!ws) return;
    const removed = controller.dropMissingTabsForWorkspace(ws, modeWorkspace, existingTabIds);
    for (const tabId of removed) {
      post(ensureChannel(), { type: "return", workspace: ws, tabId });
    }
    if (removed.length > 0) sync();
  }, [controller, sync, ensureChannel]);

  const dismissNotice = useCallback(() => {
    controller.blockedNotice = null;
    setBlockedNotice(null);
  }, [controller]);

  const isPopped = useCallback(
    (tabId: string) => poppedIds.includes(tabId),
    [poppedIds],
  );

  return useMemo(() => ({
    poppedIds,
    blockedNotice,
    popOut,
    returnTab,
    focusTab,
    dropMissingTabs,
    dismissNotice,
    isPopped,
  }), [poppedIds, blockedNotice, popOut, returnTab, focusTab, dropMissingTabs, dismissNotice, isPopped]);
}

export function usePopoutWindow(binding: PopoutBinding | null) {
  useEffect(() => {
    if (!binding) return;
    void refreshConnectedScreens();
    let channel: BroadcastChannel | null = null;
    try {
      channel = new BroadcastChannel(CHANNEL_NAME);
    } catch {
      channel = null;
    }
    const announce = () => {
      post(channel, { type: "alive", workspace: binding.workspace, tabId: binding.tabId });
    };
    announce();

    let debounce: number | null = null;
    let lastSaved: WindowGeometry | null = null;
    const persist = () => {
      const geo = readWindowGeometry(window);
      if (lastSaved && geometryEquals(lastSaved, geo)) return;
      const saved = saveGeometry(
        window.localStorage,
        binding.workspace,
        binding.tabId,
        geo,
        screensCache,
      );
      lastSaved = saved;
      post(channel, {
        type: "geometry",
        workspace: binding.workspace,
        tabId: binding.tabId,
        geometry: saved,
      });
    };
    const schedulePersist = () => {
      if (debounce != null) window.clearTimeout(debounce);
      debounce = window.setTimeout(persist, GEOMETRY_DEBOUNCE_MS);
    };

    const onMessage = (ev: MessageEvent<unknown>) => {
      const msg = parsePopoutMessage(ev.data);
      if (!msg) return;
      if (workspaceKey(msg.workspace) !== workspaceKey(binding.workspace)) return;
      if (msg.type === "ping") {
        announce();
        return;
      }
      if (msg.type === "geometry") return;
      if (msg.tabId !== binding.tabId) return;
      if (msg.type === "focus") {
        window.focus();
        return;
      }
      if (msg.type === "return") {
        persist();
        window.close();
      }
    };
    channel?.addEventListener("message", onMessage);
    window.addEventListener("resize", schedulePersist);
    const poll = window.setInterval(schedulePersist, GEOMETRY_POLL_MS);

    const onLeave = () => {
      persist();
      post(channel, { type: "closed", workspace: binding.workspace, tabId: binding.tabId });
    };
    window.addEventListener("pagehide", onLeave);

    return () => {
      if (debounce != null) window.clearTimeout(debounce);
      window.clearInterval(poll);
      window.removeEventListener("resize", schedulePersist);
      window.removeEventListener("pagehide", onLeave);
      channel?.removeEventListener("message", onMessage);
      channel?.close();
    };
  }, [binding]);
}

export function persistPopoutGeometry(binding: PopoutBinding, geo?: WindowGeometry): void {
  saveGeometry(
    window.localStorage,
    binding.workspace,
    binding.tabId,
    geo ?? readWindowGeometry(window),
    screensCache ?? null,
  );
}

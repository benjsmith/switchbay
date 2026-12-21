import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  CHANNEL_NAME,
  TabPopoutController,
  parsePopoutSearch,
  readScreenBounds,
  readWindowGeometry,
  saveGeometry,
  workspaceKey,
  type PopoutBinding,
  type PopoutMessage,
  type WindowGeometry,
} from "./tabPopout";

const PING_WAIT_MS = 1200;
const CLOSED_POLL_MS = 400;
const GEOMETRY_DEBOUNCE_MS = 250;
const GEOMETRY_POLL_MS = 500;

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
  const aliveRef = useRef<Set<string>>(new Set());
  const controller = useMemo(
    () => new TabPopoutController(
      typeof window === "undefined"
        ? { getItem: () => null, setItem: () => undefined }
        : browserStorage(),
      openBrowserWindow,
      () => readScreenBounds(window),
      typeof window === "undefined" ? "http://127.0.0.1:8765" : window.location.origin,
    ),
    [],
  );

  const sync = useCallback(() => {
    setPoppedIds(controller.poppedIds(workspaceRef.current));
    setBlockedNotice(controller.blockedNotice);
  }, [controller]);

  useEffect(() => {
    const key = workspaceKey(workspace);
    if (!key) {
      setPoppedIds([]);
      return;
    }
    controller.restoreSessions(key);
    sync();
    aliveRef.current = new Set();
    const channel = channelRef.current;
    post(channel, { type: "ping", workspace: key });
    const timer = window.setTimeout(() => {
      controller.reconcile(key, aliveRef.current);
      sync();
    }, PING_WAIT_MS);
    return () => window.clearTimeout(timer);
  }, [workspace, controller, sync]);

  useEffect(() => {
    let channel: BroadcastChannel | null = null;
    try {
      channel = new BroadcastChannel(CHANNEL_NAME);
    } catch {
      channel = null;
    }
    channelRef.current = channel;
    const onMessage = (ev: MessageEvent<PopoutMessage>) => {
      const msg = ev.data;
      if (!msg || typeof msg !== "object" || !("type" in msg)) return;
      const ws = workspaceKey(workspaceRef.current);
      if (msg.type === "alive" && workspaceKey(msg.workspace) === ws) {
        aliveRef.current.add(msg.tabId);
        controller.markPopped(ws, msg.tabId);
        sync();
        return;
      }
      if (msg.type === "closed" && workspaceKey(msg.workspace) === ws) {
        if (msg.tabId) controller.returnTab(ws, msg.tabId);
        sync();
        return;
      }
      if (msg.type === "geometry" && workspaceKey(msg.workspace) === ws) {
        controller.rememberGeometry(ws, msg.tabId, msg.geometry);
      }
    };
    channel?.addEventListener("message", onMessage);
    const poll = window.setInterval(() => {
      const ws = workspaceKey(workspaceRef.current);
      if (!ws) return;
      const returned = controller.handleClosed(ws);
      if (returned.length > 0) sync();
    }, CLOSED_POLL_MS);
    return () => {
      window.clearInterval(poll);
      channel?.removeEventListener("message", onMessage);
      channel?.close();
      channelRef.current = null;
    };
  }, [controller, sync]);

  const popOut = useCallback((tabId: string) => {
    const result = controller.popOut(workspaceRef.current, tabId);
    sync();
    return result;
  }, [controller, sync]);

  const returnTab = useCallback((tabId: string) => {
    const ws = workspaceKey(workspaceRef.current);
    post(channelRef.current, { type: "return", workspace: ws, tabId });
    controller.returnTab(ws, tabId);
    sync();
  }, [controller, sync]);

  const focusTab = useCallback((tabId: string) => {
    const ws = workspaceKey(workspaceRef.current);
    if (controller.focus(ws, tabId)) return true;
    post(channelRef.current, { type: "focus", workspace: ws, tabId });
    return true;
  }, [controller]);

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
    dismissNotice,
    isPopped,
  }), [poppedIds, blockedNotice, popOut, returnTab, focusTab, dismissNotice, isPopped]);
}

export function usePopoutWindow(binding: PopoutBinding | null) {
  useEffect(() => {
    if (!binding) return;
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
    const persist = () => {
      const geo = readWindowGeometry(window);
      const saved = saveGeometry(
        window.localStorage,
        binding.workspace,
        binding.tabId,
        geo,
        readScreenBounds(window),
      );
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

    const onMessage = (ev: MessageEvent<PopoutMessage>) => {
      const msg = ev.data;
      if (!msg || typeof msg !== "object") return;
      if (workspaceKey(msg.workspace) !== workspaceKey(binding.workspace)) return;
      if (msg.type === "ping") {
        announce();
        return;
      }
      if ("tabId" in msg && msg.tabId !== binding.tabId) return;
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
    window.addEventListener("beforeunload", onLeave);

    return () => {
      if (debounce != null) window.clearTimeout(debounce);
      window.clearInterval(poll);
      window.removeEventListener("resize", schedulePersist);
      window.removeEventListener("pagehide", onLeave);
      window.removeEventListener("beforeunload", onLeave);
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
    readScreenBounds(window),
  );
}

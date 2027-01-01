import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Shell from "./layout/Shell";
import TopBar from "./layout/TopBar";
import SettingsModal from "./layout/SettingsModal";
import { PublicWriteDialog } from "./layout/LeakageControls";
import StoppedOverlay from "./layout/StoppedOverlay";
import HelpModal from "./layout/HelpModal";
import FirstRunWizard from "./layout/FirstRunWizard";
import CommandPalette from "./layout/CommandPalette";
import Sidebar from "./sidebar/Sidebar";
import CenterColumn from "./center/CenterColumn";
import { TabsProvider } from "./center/TabsContext";
import { registerBuiltinTabs } from "./center/builtinTabs";
import { loadPackTabs } from "./center/packTabs";
import PopoutTabWindow from "./center/PopoutTabWindow";
import { neighborTabId } from "./center/tabPopout";
import { currentPopoutBinding, useMainTabPopout } from "./center/useTabPopout";

// Register built-in tab kinds with the tab registry once at module
// load — runs before <App /> first renders so TabStrip's lookup
// returns hits on the initial paint. Pack-loaded tab kinds layer on
// top via loadPackTabs() (an effect below).
registerBuiltinTabs();
import Rail, { type RailEntry } from "./rail/Rail";
import {
  EMPTY_STRIP,
  mergeHydrateSnap,
  parseProgress,
  parseSteer,
  reduceStrip,
  requestSteer,
  requestStop,
  type SteerMsg,
} from "./rail/runProgress";
import { toast } from "./lib/toast";
import ZenShell from "./zen/ZenShell";
import { readUiMode, type UiMode } from "./layout/ModeToggle";
import type { ZenArtifact } from "./zen/ZenSurfaceHost";
import { ZEN_SYNTHETIC, isZenSynthetic } from "./zen/surfaces";
import type { TerminalWsApi } from "./rail/PtyThreadSurface";
import type { ActiveRun } from "./center/activeRun";
import { noteAssistantDelta, noteAssistantSegmentEnd, noteVoiceRun, threadIsBusy } from "./rail/voiceTalk";
import { speakIfLive } from "./rail/TalkButton";
import { shouldSpeakShared } from "./lib/threadShare";
import { installKeyRegistry, registerChord, registerCombo } from "./keys";
import { RailSocket, type Mode, type Selection, type ServerMessage, type TabSpec, type WikiHealthReview, type CurateCapReview, type Workspaces } from "./ws";
import { applyActPolicy, bindActPolicy, loadActPolicy } from "./lib/actPolicy";
import { applyWebPolicy, bindWebPolicy, loadWebPolicy } from "./lib/webPolicy";
import { setFocusedThreadId } from "./lib/focusedThread";
import { SelectionProvider } from "./selection/SelectionContext";
import "./palette.css";    // theme vars + wiki-type palette + shared markdown view
import { refreshEmbedSettings, useCeGraph } from "./widgets/embed/useProxiedSkillEmbeds";
import { dropWikiHealthEntries, shouldFetchWikiHealthPending, wikiIsOff } from "./lib/wikiMode";
import { defaultLandingTabId, landingTabOnProfileSwitch } from "./lib/overview";
import { mergePendingPermissions } from "./lib/pendingPermissions";
import { FULL_PRODUCT, graphAllowed } from "./product/productTheme";
import { applyTypePalette } from "./product/applyTypePalette";
import { applyMetaOntologyChrome } from "./widgets/embed/metaOntologyChrome";
import type { ProductView } from "./ws";
import { queuePreviewFocus } from "./lib/livePreview";
import { getCeEmbedSession, resetCeEmbedSession } from "./widgets/embed/ceEmbedSession";
import type { GraphData } from "./lib/graphTypes";
import Walkthrough, { maybeAutoStartWalkthrough } from "./walkthrough/Walkthrough";
import UploadVaultDialog from "./widgets/upload/UploadVaultDialog";
import {
  stashFormula, stashSheetSelect, stashSheetValues, stashSql, stashSketchShow, stashPlotShow,
} from "./lib/pendingUiCommands";
import { loadGraph } from "./lib/daemonReads";
import {
  helloMatchesPendingSwitch,
  onWorkspaceSwitchFailed,
  onWorkspaceSwitching,
  settleWorkspaceSwitch,
  switchWorkspace,
} from "./lib/workspaceSwitch";
import { notifyHtmlDeckOpen } from "./widgets/htmldeck/htmlDeckOpen";
import { notifyReportDocOpen } from "./widgets/library/reportDocOpen";
import { notifyReportOpen } from "./widgets/report/reportOpen";
import {
  installSyHostMarker, vaultExtractedPath, type VaultSourceDetail,
} from "./lib/localPath";

// CE wiki-view / vault.js: advertise that this document is a Switchbay
// host so "open full vault source" can land in an Editor tab.
installSyHostMarker();

const EMPTY_MODE: Mode = { name: "—", tabs: [] };
const EMPTY_WORKSPACES: Workspaces = { paths: [], active: null };

// localStorage key for the last workspace snapshot. Used to paint
// the dropdown immediately on page reload while the WS connection +
// /api/workspaces round-trip is still warming up — the real fetch
// overwrites once it arrives. Without this the dropdown sat at "—"
// for 5-10 seconds after every reload because the chrome was
// gated on the daemon answering.
const WORKSPACE_CACHE_KEY = "sy.workspaces.snapshot";

function readCachedWorkspaces(): { workspace: string; workspaces: Workspaces } {
  try {
    const raw = localStorage.getItem(WORKSPACE_CACHE_KEY);
    if (!raw) return { workspace: "", workspaces: EMPTY_WORKSPACES };
    const parsed = JSON.parse(raw) as {
      workspace?: string; workspaces?: Workspaces;
    };
    return {
      workspace: typeof parsed.workspace === "string" ? parsed.workspace : "",
      workspaces:
        parsed.workspaces
        && Array.isArray(parsed.workspaces.paths)
          ? parsed.workspaces : EMPTY_WORKSPACES,
    };
  } catch {
    return { workspace: "", workspaces: EMPTY_WORKSPACES };
  }
}

function writeCachedWorkspaces(workspace: string, workspaces: Workspaces): void {
  try {
    localStorage.setItem(
      WORKSPACE_CACHE_KEY,
      JSON.stringify({ workspace, workspaces }),
    );
  } catch {
    // Quota / disabled storage — nothing to do; cache is best-effort.
  }
}

function workspaceKey(p?: string | null): string {
  return (p || "").replace(/\/+$/, "");
}

function sameWorkspace(a?: string | null, b?: string | null): boolean {
  const ka = workspaceKey(a);
  const kb = workspaceKey(b);
  return ka.length > 0 && ka === kb;
}

type UpdateComponentResult = {
  label?: string;
  status?: string;
  from?: string | null;
  to?: string | null;
  detail?: string | null;
};

/** One line per component from POST /api/update, or "" when absent. */
function updateResultLines(rows: UpdateComponentResult[] | undefined): string {
  if (!Array.isArray(rows) || !rows.some((r) => r.status)) return "";
  const lines = rows.map((r) => {
    const label = r.label || "?";
    const detail = (r.detail || "").trim();
    switch (r.status) {
      case "updated":
        return `${label}: ${r.from || "?"} → ${r.to || "?"}`;
      case "unchanged":
        return detail === "not installed"
          ? `${label}: not installed`
          : `${label}: up to date${r.to ? ` (${r.to})` : ""}`;
      case "skipped":
        return `${label}: skipped${detail ? ` — ${detail}` : ""}`;
      case "failed":
        return `${label}: failed${detail ? ` — ${detail}` : ""}`;
      default:
        return `${label}: ${r.status || "?"}`;
    }
  });
  return lines.join("\n");
}

export default function App() {
  // RailSocket lives entirely inside the WS effect below — see the long
  // comment there for why useMemo would leak a second connection in
  // React StrictMode dev mode.
  const socketRef = useRef<RailSocket | null>(null);
  const popoutBind = useMemo(() => currentPopoutBinding(), []);
  const popoutBindRef = useRef(popoutBind);
  popoutBindRef.current = popoutBind;
  const [popoutMismatch, setPopoutMismatch] = useState(false);
  const [modeWorkspace, setModeWorkspace] = useState<string | null>(null);
  const popoutMismatchRef = useRef(false);
  popoutMismatchRef.current = popoutMismatch;
  // Seed from localStorage so the dropdown paints the active
  // workspace immediately on reload. Real values overwrite when
  // /api/workspaces resolves below.
  const cachedInit = useMemo(() => readCachedWorkspaces(), []);
  const [workspace, setWorkspace] = useState(
    popoutBind?.workspace || cachedInit.workspace,
  );
  const [mode, setMode] = useState<Mode>(EMPTY_MODE);
  const [workspacesState, setWorkspacesState] = useState<Workspaces>(cachedInit.workspaces);
  const [workspaceHydrating, setWorkspaceHydrating] = useState(false);
  const workspaceHydratingRef = useRef(false);
  workspaceHydratingRef.current = workspaceHydrating;
  const suppressRailHydrateRef = useRef(false);
  const railEpochRef = useRef(0);
  const switchSnapshotRef = useRef<{
    workspace: string;
    workspaces: Workspaces;
    entries: RailEntry[];
    thread: string | null;
    kind: string | null;
  } | null>(null);
  // Persist every workspace state transition so the next reload's
  // dropdown is hot from the first paint.
  useEffect(() => {
    if (popoutBind) return;
    writeCachedWorkspaces(workspace, workspacesState);
  }, [workspace, workspacesState, popoutBind]);
  const [activeTab, setActiveTab] = useState<string | null>(popoutBind?.tabId ?? null);
  const tabPopout = useMainTabPopout(popoutBind ? "" : workspace);
  const [entries, setEntries] = useState<RailEntry[]>([]);
  const entriesRef = useRef<RailEntry[]>([]);
  entriesRef.current = entries;
  const [runStrip, setRunStrip] = useState(EMPTY_STRIP);
  const runStripRef = useRef(runStrip);
  runStripRef.current = runStrip;
  const workspacesStateRef = useRef(cachedInit.workspaces);
  workspacesStateRef.current = workspacesState;
  // Permission cards NOT owned by the focused thread — external CLI
  // sessions (bench runs, scripts) and background threads. Rendered in
  // the rail's pinned "outside this thread" strip, never the
  // transcript, so parallel sessions can't bleed into the open
  // conversation.
  const [otherPerms, setOtherPerms] = useState<
    Extract<RailEntry, { source: "permission" }>[]
  >([]);
  // Generation clock for permission cards. A pending snapshot taken at
  // `startedGen` must not drop a card that arrived later, and must not
  // put back a card that settled later.
  const permGenRef = useRef(0);
  const permArrivedRef = useRef(new Map<string, number>());
  const permResolvedRef = useRef(new Map<string, number>());
  const [graphData, setGraphData] = useState<GraphData | null>(null);
  const [graphError, setGraphError] = useState<string | null>(null);
  // Bumped by the Graph tab's Retry affordance to re-run the fetch effect.
  const [graphReloadTick, setGraphReloadTick] = useState(0);
  const [selection, setSelectionLocal] = useState<Selection | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsFocus, setSettingsFocus] = useState<string | null>(null);
  useEffect(() => {
    const onOpen = (ev: Event) => {
      setSettingsOpen(true);
      const section = (ev as CustomEvent<{ section?: string }>).detail?.section ?? null;
      setSettingsFocus(section);
    };
    window.addEventListener("sy:open-settings", onOpen);
    return () => window.removeEventListener("sy:open-settings", onOpen);
  }, []);
  // Non-null once the daemon is stopping (user Quit / `/quit`), which
  // switches the whole app to a "stopped" overlay and halts reconnects.
  const [stopped, setStopped] = useState<{ reason?: string } | null>(null);
  const [helpOpen, setHelpOpen] = useState(false);
  const [helpTopic, setHelpTopic] = useState<string | null>(null);
  const [walkthroughOpen, setWalkthroughOpen] = useState(false);
  const walkthroughAutoTriedRef = useRef(false);
  // False until we know the first-install tour is neither pending nor
  // running. Other first-run surfaces (the FirstRunWizard modal) wait
  // on this so they don't land on top of the tour's coach-marks.
  const [walkthroughSettled, setWalkthroughSettled] = useState(false);
  // ── UI mode: Power (3-column) ↔ Zen (graph + surface + floating
  // chat). Sibling shells in the same tree — all state here survives
  // the toggle. ModeToggle announces flips via `sy:ui-mode`.
  const [uiMode, setUiMode] = useState<UiMode>(readUiMode);
  const [product, setProduct] = useState<ProductView>(FULL_PRODUCT);
  // Bumped whenever a newer product snapshot is applied. An in-flight
  // /api/product response that started earlier must not overwrite it:
  // that stale body can drop a just-saved Zen surface such as Browser.
  const productEpochRef = useRef(0);
  const applyProduct = useCallback((next: ProductView) => {
    productEpochRef.current += 1;
    setProduct(next);
  }, []);
  const uiModeRef = useRef(uiMode);
  useEffect(() => { uiModeRef.current = uiMode; }, [uiMode]);
  useEffect(() => {
    const onMode = (ev: Event) => {
      const m = (ev as CustomEvent<{ mode?: UiMode }>).detail?.mode;
      if (m === "power" || m === "zen") setUiMode(m);
    };
    window.addEventListener("sy:ui-mode", onMode);
    return () => window.removeEventListener("sy:ui-mode", onMode);
  }, []);
  // CE's graph sizes itself from the pane box on window resize. A
  // Power ↔ Zen swap changes that box without a window resize, and a
  // rebuild can leave the canvas at the previous pane's width.
  useEffect(() => {
    const id = window.requestAnimationFrame(() => {
      window.dispatchEvent(new Event("resize"));
    });
    return () => window.cancelAnimationFrame(id);
  }, [uiMode]);
  useEffect(() => {
    if (product.ui_mode_lock || product.defaults?.ui_mode_lock) {
      const locked = product.defaults?.ui_mode === "power" ? "power" : "zen";
      try { localStorage.setItem("sy:ui-mode", locked); } catch { /* quota */ }
      setUiMode(locked);
      window.dispatchEvent(new CustomEvent("sy:ui-mode", { detail: { mode: locked } }));
    } else if (product.defaults?.ui_mode === "zen" || product.defaults?.ui_mode === "power") {
      try {
        if (!localStorage.getItem("sy:ui-mode")) {
          localStorage.setItem("sy:ui-mode", product.defaults.ui_mode);
          setUiMode(product.defaults.ui_mode);
        }
      } catch { /* quota */ }
    }
  }, [product]);
  useEffect(() => {
    const epoch = productEpochRef.current;
    let cancelled = false;
    void fetch("/api/product").then((r) => r.ok ? r.json() : null).then((body) => {
      if (cancelled || epoch !== productEpochRef.current) return;
      if (body && body.id) applyProduct(body as ProductView);
    }).catch(() => { /* mock or older daemon */ });
    return () => { cancelled = true; };
  }, [workspace, applyProduct]);
  // Zen right-pane surface: a tab id or "agents" (null = first tab).
  const [zenSurface, setZenSurface] = useState<string | null>(null);
  // Zen pending-artifact marker: set when an agent produces/updates a
  // surface; NEVER auto-switches the pane (charter ruling) — cleared
  // by any of the three one-click jump paths (badge / palette /
  // response-half arrow) or by the user reaching the surface anyway.
  const [zenArtifact, setZenArtifact] = useState<ZenArtifact | null>(null);
  const zenArtifactRef = useRef<ZenArtifact | null>(null);
  useEffect(() => { zenArtifactRef.current = zenArtifact; }, [zenArtifact]);
  const [oldestEventId, setOldestEventId] = useState<number | null>(null);
  const [hasMoreHistory, setHasMoreHistory] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);
  // Currently-executing run ids (polled), so the rail can mark run
  // blocks live vs done and drive the focus-switcher.
  const [activeRunIds, setActiveRunIds] = useState<Set<string>>(() => new Set());
  // Full run records from the same poll — rail toasts, Zen count,
  // workspace-switch jump. Ref so callbacks can read the latest
  // without re-subscribing.
  const [activeRuns, setActiveRuns] = useState<ActiveRun[]>([]);
  const activeRunsRef = useRef<ActiveRun[]>([]);
  // Bumped whenever the daemon broadcasts `files_changed` (page save,
  // file delete, fileops dup, an agent's Write/Edit, external edit).
  // Sidebar uses it to refetch /api/tree, App uses it to re-fetch
  // /api/graph/data so the pages list stays in sync.
  const [filesVersion, setFilesVersion] = useState(0);
  // Live entries get ids past 1e9 so they can never collide with the
  // event_ids assigned to hydrated rows from /api/rail/events.
  const idRef = useRef(1_000_000_000);
  const graphDataRef = useRef<GraphData | null>(null);
  // Focused workspace, mirrored into a ref so the once-mounted rail
  // socket handler can filter agent events by workspace without being
  // re-subscribed on every switch. The rail is strictly per-workspace:
  // live agent events for a run in ANOTHER workspace are dropped here
  // (the cross-workspace Agent Dashboard surfaces them instead).
  const focusedWsRef = useRef("");
  // run_ids dropped as belonging to another workspace — so their later
  // tool_use / tool_result / error frames (which don't carry workspace)
  // are also kept out of the rail.
  const foreignRunsRef = useRef<Set<string>>(new Set());
  // Focused thread (Workspace → Thread → Run → Turn). The rail shows
  // exactly one thread; runs of other threads in the SAME workspace
  // stream to their own transcript only (dashboard's business).
  // Mirrored into a ref for the once-mounted socket handler.
  const [focusedThread, setFocusedThread] = useState<string | null>(null);
  useEffect(() => {
    setFocusedThreadId(focusedThread);
    window.dispatchEvent(new CustomEvent("sy:permissions-changed"));
    void loadActPolicy().catch(() => undefined);
    void loadWebPolicy().catch(() => undefined);
  }, [focusedThread]);
  const focusedThreadRef = useRef<string | null>(null);
  // The focused thread's kind decides the rail surface: transcript +
  // composer ('structured-agent') vs xterm ('interactive-pty').
  const [focusedThreadKind, setFocusedThreadKind] = useState<string | null>(null);
  const focusedThreadKindRef = useRef<string | null>(null);
  // runId → {threadId, workspace, provider}, learned from RUN_STARTED.
  // Later frames carry only runId, so per-frame thread routing (and
  // the background-completion toasts' jump target) resolve through
  // this. Runs from before this page loaded are unknown → treated as
  // not-focused (dropped), which is the safe default.
  const runMetaRef = useRef<Map<string, {
    threadId: string; workspace?: string; provider?: string;
    hideFromRail?: boolean;
  }>>(new Map());
  // Live AG-UI frames after RUN_STARTED carry only runId. A workspace
  // switch must keep dropping the previous workspace's stream even
  // when those runs were accepted while we were focused there.
  const belongsToFocusedRail = (runId: string): boolean => {
    if (foreignRunsRef.current.has(runId)) return false;
    const meta = runMetaRef.current.get(runId);
    if (!meta) return false;
    if (meta.hideFromRail) return false;
    if (
      meta.workspace
      && focusedWsRef.current
      && !sameWorkspace(meta.workspace, focusedWsRef.current)
    ) {
      foreignRunsRef.current.add(runId);
      return false;
    }
    return meta.threadId === focusedThreadRef.current;
  };
  // Transient bottom-right toasts: background runs finishing, and
  // "runs continue in background" on switch-away.
  type Toast = {
    id: number;
    text: string;
    err?: boolean;
    jump?: { workspace?: string; threadId: string; kind?: string };
    /** "Open" button that switches to this workspace (merge done). */
    switchTo?: string;
    /** "Open" button that goes to an agent result made in the background. */
    openKind?: string;
    openSelection?: Selection | null;
  };
  const [toasts, setToasts] = useState<Toast[]>([]);
  const pushToast = useCallback((t: Omit<Toast, "id">, ttlMs = 8000) => {
    const id = ++idRef.current;
    setToasts((cur) => [...cur.slice(-3), { ...t, id }]);
    window.setTimeout(() => {
      setToasts((cur) => cur.filter((x) => x.id !== id));
    }, ttlMs);
  }, []);
  useEffect(() => {
    graphDataRef.current = graphData;
  }, [graphData]);

  // Global toast bridge: any component can raise a toast via the
  // `sy:toast` event (see lib/toast.ts) so a user-initiated action that
  // fails deep in the tree surfaces instead of dying silently.
  useEffect(() => {
    const onToast = (ev: Event) => {
      const d = (ev as CustomEvent<{ text?: string; err?: boolean }>).detail;
      if (d?.text) pushToast({ text: d.text, err: d.err });
    };
    window.addEventListener("sy:toast", onToast);
    return () => window.removeEventListener("sy:toast", onToast);
  }, [pushToast]);

  const selectionClosedAt = useRef(0);
  /** Local update + push to daemon. Stable across renders. */
  const setSelection = useCallback((s: Selection | null) => {
    if (s == null) selectionClosedAt.current = Date.now();
    setSelectionLocal(s);
    socketRef.current?.send({ type: "selection_set", selection: s });
  }, []);

  // User-requested stop (Settings → Quit). Show the overlay + halt the
  // socket optimistically, THEN ask the daemon to exit — so the window
  // reads as "stopped" the instant you confirm, even before the daemon
  // dies (and doesn't reconnect-loop once it does). The daemon also
  // broadcasts daemon.shutdown to any *other* open window.
  const requestQuit = useCallback(async () => {
    setStopped({ reason: "user" });
    socketRef.current?.close();
    try {
      await fetch("/api/quit", { method: "POST" });
    } catch {
      // The daemon may die before the response lands — that's success.
    }
  }, []);

  // User-requested restart (Settings → Restart). Unlike Quit we DON'T
  // show the stopped overlay or close the socket: the process comes
  // back on its own (launchd job, or a delayed re-exec of this serve),
  // and the boot_id watcher (devReload.ts) auto-reloads the PWA.
  const requestRestart = useCallback(async () => {
    try {
      const r = await fetch("/api/restart", { method: "POST" });
      if (r.ok) {
        pushToast({ text: "Restarting Switch Bay… it'll reconnect automatically." });
        return;
      }
      const body = (await r.json().catch(() => null)) as { error?: string } | null;
      pushToast({ text: body?.error || "Couldn't restart Switch Bay.", err: true }, 12000);
    } catch {
      // A dropped connection here usually means the restart already took
      // the daemon down — treat as success; devReload reloads on return.
      pushToast({ text: "Restarting Switch Bay… it'll reconnect automatically." });
    }
  }, [pushToast]);

  // Settings → Update: check GitHub, apply older Switch Bay / CE /
  // curiosity-merge / okstratr releases, then the same restart path as
  // above so the boot_id watcher reloads the PWA. The toast lists one
  // line per component so a skipped or failed skill is visible.
  const requestUpdate = useCallback(async () => {
    pushToast({ text: "Checking GitHub for updates…" });
    try {
      const r = await fetch("/api/update", { method: "POST" });
      const body = (await r.json().catch(() => null)) as {
        ok?: boolean;
        error?: string;
        summary?: string;
        updated?: boolean;
        restarted?: boolean;
        restart_error?: string;
        components?: UpdateComponentResult[];
      } | null;
      const perComponent = updateResultLines(body?.components);
      const summary = (perComponent || body?.summary || body?.error || "").trim();
      const sep = perComponent ? "\n" : " ";
      if (!r.ok && !summary) {
        pushToast({ text: body?.error || "Couldn't check for updates.", err: true }, 12000);
        return;
      }
      if (body?.restarted) {
        pushToast({
          text: (summary || "Update finished.") + sep + "Restarting… it'll reconnect automatically.",
        });
        return;
      }
      if (body?.restart_error) {
        pushToast({
          text: (summary || "Updates applied.") + sep + body.restart_error,
          err: true,
        }, 14000);
        return;
      }
      pushToast(
        { text: summary || (body?.ok ? "Already up to date." : "Update failed."), err: !body?.ok },
        body?.ok ? 8000 : 12000,
      );
    } catch {
      // Connection dropped mid-restart — same success path as Restart.
      pushToast({ text: "Restarting Switch Bay… it'll reconnect automatically." });
    }
  }, [pushToast]);

  // RailSocket lifecycle: created INSIDE the effect (not via useMemo)
  // so React 18 StrictMode's deliberate double-mount can clean up the
  // first instance via the cleanup, instead of leaving two persistent
  // WS connections that each receive the daemon's hello and produce a
  // duplicated "connected · …" entry in the rail.
  // Pack-supplied tab kinds: load once on boot. Independent of the
  // WS lifecycle since the registry is module-scoped — a stale pack
  // import wouldn't be cleaned up by re-mounting App, so we only
  // run the loader once even under StrictMode's double-mount.
  useEffect(() => { void loadPackTabs(); }, []);

  // Central keybinding registry (charter rule): one listener owns all
  // shortcuts. Installed once; components register their own bindings.
  useEffect(() => installKeyRegistry(), []);
  // ⌘K → W: open the workspace switcher (it listens for the event).
  useEffect(() => registerChord({
    key: "w",
    description: "Switch workspace",
    handler: () => window.dispatchEvent(new CustomEvent("sy:open-workspace-switcher")),
  }), []);
  // Tab scoping (control surface v1): thread-scoped tabs render only
  // while their thread is focused. Filtered client-side so a thread
  // switch shows/hides them instantly, no round-trip.
  // Graph is Curiosity Engine's viewer; without a CE install the tab
  // (and every route into it) is hidden rather than shown broken.
  const ceGraph = useCeGraph();
  const ceInstalled = !(ceGraph !== null && !ceGraph.installed);
  const graphHidden = !graphAllowed(product, ceInstalled);
  const graphHiddenRef = useRef(graphHidden);
  graphHiddenRef.current = graphHidden;
  const visibleTabs = useMemo(
    () => mode.tabs.filter(
      (t) => (!t.thread || t.thread === focusedThread)
        && !(graphHidden && t.kind === "graph"),
    ),
    [mode, focusedThread, graphHidden],
  );
  // If the active tab just went out of scope (thread switch), fall
  // back to the first visible one.
  useEffect(() => {
    if (popoutBind) {
      setActiveTab(popoutBind.tabId);
      return;
    }
    if (activeTab && !visibleTabs.some((t) => t.id === activeTab)) {
      setActiveTab(visibleTabs[0]?.id ?? null);
      return;
    }
    if (activeTab && tabPopout.isPopped(activeTab)) {
      const next = neighborTabId(
        visibleTabs.map((t) => t.id),
        activeTab,
        activeTab,
      );
      const docked = visibleTabs.find((t) => !tabPopout.isPopped(t.id));
      setActiveTab(next && !tabPopout.isPopped(next) ? next : (docked?.id ?? null));
    }
  }, [visibleTabs, activeTab, popoutBind, tabPopout]);

  // A profile switch keeps the current tab when it is still visible, so
  // Coder stayed on Editor until reload. Apply that profile's landing tab.
  const landedProductRef = useRef<string | null>(null);
  const pendingLandingRef = useRef<{ previousId: string; nextId: string } | null>(null);
  useEffect(() => {
    if (!product.id) return;
    if (landedProductRef.current === null) {
      landedProductRef.current = product.id;
      return;
    }
    if (landedProductRef.current !== product.id) {
      pendingLandingRef.current = {
        previousId: landedProductRef.current,
        nextId: product.id,
      };
      landedProductRef.current = product.id;
    }
    const pending = pendingLandingRef.current;
    if (!pending || pending.nextId !== product.id) return;
    if (popoutBind) return;
    const landing = landingTabOnProfileSwitch(
      pending.previousId,
      pending.nextId,
      { ...mode, product },
      visibleTabs.map((tab) => tab.id),
    );
    if (landing) {
      setActiveTab(landing);
      pendingLandingRef.current = null;
    }
  }, [product, mode, visibleTabs, popoutBind]);

  const onPopOutTab = useCallback((tabId: string) => {
    const result = tabPopout.popOut(tabId);
    if (!result.ok) return;
    if (activeTab === tabId) {
      const dockedIds = visibleTabs
        .filter((t) => t.id !== tabId && t.source !== "system")
        .map((t) => t.id);
      const fallbackIds = dockedIds.length > 0
        ? dockedIds
        : visibleTabs.filter((t) => t.id !== tabId).map((t) => t.id);
      setActiveTab(neighborTabId([tabId, ...fallbackIds], tabId, activeTab));
    }
  }, [tabPopout, activeTab, visibleTabs]);

  useEffect(() => {
    if (popoutBind) return;
    tabPopout.dropMissingTabs(mode.tabs.map((t) => t.id), modeWorkspace);
  }, [mode.tabs, modeWorkspace, popoutBind, tabPopout, workspace]);

  const onSelectCenterTab = useCallback((tabId: string) => {
    if (tabPopout.isPopped(tabId)) {
      tabPopout.focusTab(tabId);
      return;
    }
    setActiveTab(tabId);
  }, [tabPopout]);

  // Zen right-pane surfaces: everything except the graph (always on
  // the left) and terminal tabs (Zen's pty lives in the chat box /
  // promoted pane — a terminal surface here would double-attach the
  // session and the two xterms would fight over winsize).
  const zenTabs = useMemo(
    () => {
      const tabs = visibleTabs.filter((t) => t.kind !== "graph" && t.kind !== "terminal");
      const allow = product.zen_surfaces;
      if (!allow || allow.length === 0) return tabs;
      return tabs.filter((t) => allow.includes(t.id));
    },
    [visibleTabs, product.zen_surfaces],
  );
  // Drop a stale surface id (workspace switch replaced the tab set).
  // Synthetic surfaces (Browser, Chat) aren't tabs and always survive.
  useEffect(() => {
    if (zenSurface && !isZenSynthetic(zenSurface)
        && !zenTabs.some((t) => t.id === zenSurface)) {
      setZenSurface(null);
    }
  }, [zenTabs, zenSurface]);

  /** Dropdown pick: reaching the pending artifact's surface by hand
   *  also clears the pulse. */
  const setZenSurfaceChecked = useCallback((s: string) => {
    setZenSurface(s);
    setZenArtifact((cur) => {
      if (!cur || isZenSynthetic(s)) return cur;
      const t = mode.tabs.find((x) => x.id === s);
      return t && t.kind === cur.kind ? null : cur;
    });
  }, [mode]);

  /** One-click jump to the newest artifact — shared by the pulse
   *  badge, the ⌘K palette entry, and the response-half arrow. The
   *  daemon's artifact event carries a ready-to-apply selection, so
   *  the jump lands on the exact plot/deck/page, not just the tab. */
  const jumpToArtifact = useCallback(() => {
    const cur = zenArtifactRef.current;
    if (!cur) return;
    if (cur.selection) setSelection(cur.selection);
    const t = mode.tabs.find((x) => x.kind === cur.kind);
    if (t) setZenSurface(t.id);
    setZenArtifact(null);
  }, [mode, setSelection]);

  // ⌘K → G: cycle to the next tab. ⌘1..9: tab by position. Both walk
  // the VISIBLE set so scoped-out tabs don't swallow a keystroke.
  // In Zen the same keys walk the right-pane surfaces instead
  // (Agents joins the ⌘K→G cycle as the last stop).
  useEffect(() => {
    const disposers = [
      registerChord({
        key: "g",
        description: "Next tab",
        handler: () => {
          if (uiModeRef.current === "zen") {
            const order = [
              ...zenTabs.map((t) => t.id),
              ...ZEN_SYNTHETIC.map((s) => s.id),
            ];
            if (order.length === 0) return;
            setZenSurface((cur) => {
              const i = order.indexOf(cur ?? zenTabs[0]?.id ?? order[0]!);
              return order[(i + 1) % order.length]!;
            });
            return;
          }
          setActiveTab((cur) => {
            const docked = visibleTabs.filter((t) => !tabPopout.isPopped(t.id));
            if (docked.length === 0) return cur;
            const i = docked.findIndex((t) => t.id === cur);
            return docked[(i + 1) % docked.length]!.id;
          });
        },
      }),
      ...Array.from({ length: 9 }, (_, n) => registerCombo({
        key: String(n + 1),
        description: `Tab ${n + 1}`,
        handler: () => {
          if (uiModeRef.current === "zen") {
            const t = zenTabs[n];
            if (t) setZenSurface(t.id);
            return;
          }
          const t = visibleTabs[n];
          if (!t) return;
          if (tabPopout.isPopped(t.id)) {
            tabPopout.focusTab(t.id);
            return;
          }
          setActiveTab(t.id);
        },
      })),
    ];
    return () => { for (const d of disposers) d(); };
  }, [visibleTabs, zenTabs, tabPopout]);

  // ── Terminal pop-out (pty thread ↔ center tab) ────────────────
  // The tab for the FOCUSED thread, when it's popped out. Drives the
  // rail's "lives in a tab" placeholder — never render two xterms
  // against one session (they'd fight over winsize).
  const poppedTerminalTab = useMemo(() => {
    if (!focusedThread) return null;
    const t = mode.tabs.find(
      (x) =>
        x.kind === "terminal"
        && String(
          (x.payload as { thread_id?: unknown } | undefined)?.thread_id ?? "",
        ) === focusedThread,
    );
    return t ? { id: t.id, title: t.title } : null;
  }, [mode, focusedThread]);

  /** ⇱ from the rail pty surface: create (idempotently) the thread's
   *  terminal tab and switch to it. The tab is merged into mode
   *  optimistically — waiting for the hello broadcast would let the
   *  active-tab fallback effect bounce off the not-yet-known id. */
  const onPopOutTerminal = useCallback(async (threadId: string) => {
    try {
      const r = await fetch("/api/tabs/terminal", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ thread_id: threadId }),
      });
      if (!r.ok) return;
      const b = (await r.json()) as { tab?: TabSpec };
      const tab = b.tab;
      if (!tab?.id) return;
      setMode((cur) =>
        cur.tabs.some((t) => t.id === tab.id)
          ? cur
          : { ...cur, tabs: [...cur.tabs, tab] },
      );
      setActiveTab(tab.id);
    } catch { /* daemon down */ }
  }, []);

  /** ⇲ from the rail placeholder: drop the tab; the pty surface
   *  reclaims the rail on the next render. */
  const onPopInTerminalTab = useCallback(async (tabId: string) => {
    try {
      await fetch("/api/tabs/terminal/remove", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ tab_id: tabId }),
      });
      setMode((cur) => ({ ...cur, tabs: cur.tabs.filter((t) => t.id !== tabId) }));
    } catch { /* daemon down */ }
  }, []);

  /** Close a vault-source Editor tab (user markdown with pinned path).
   *  Optimistic strip update + neighbor activation; hello broadcast
   *  reconciles. Core Editor is never closable via this path. */
  const closeTab = useCallback(async (tabId: string) => {
    try {
      const r = await fetch("/api/tabs/vault-doc/remove", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ tab_id: tabId }),
      });
      if (!r.ok) return;
      let neighbor: string | null = null;
      setMode((cur) => {
        const idx = cur.tabs.findIndex((t) => t.id === tabId);
        if (idx < 0) return cur;
        const tab = cur.tabs[idx]!;
        if (tab.source !== "user" || tab.kind !== "markdown") return cur;
        const path = (tab.payload as { path?: unknown } | undefined)?.path;
        if (typeof path !== "string" || !path.startsWith("vault/")) return cur;
        neighbor =
          cur.tabs[idx + 1]?.id
          ?? cur.tabs[idx - 1]?.id
          ?? cur.tabs.find((t) => t.id !== tabId)?.id
          ?? null;
        return { ...cur, tabs: cur.tabs.filter((t) => t.id !== tabId) };
      });
      setActiveTab((cur) => (cur === tabId ? neighbor : cur));
      setZenSurface((cur) => (cur === tabId ? neighbor : cur));
    } catch { /* daemon down — hello will resync if it recovers */ }
  }, []);

  /** Scope-toggle from the tab strip: user tabs flip between
   *  workspace-wide and scoped-to-the-focused-thread. The hello
   *  broadcast carries the updated mode back to every client. */
  const onToggleTabScope = useCallback(async (tab: TabSpec) => {
    const target = tab.thread ? null : focusedThreadRef.current;
    if (!tab.thread && !target) return; // nothing to scope to yet
    try {
      await fetch("/api/tabs/scope", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ tab_id: tab.id, thread_id: target }),
      });
    } catch { /* daemon down */ }
  }, []);

  // Paint the destination workspace as soon as the user picks it.
  // Hello and graph/wiki hydration follow; a failed switch reverts.
  useEffect(() => {
    const applyPath = (path: string) => {
      if (!switchSnapshotRef.current) {
        switchSnapshotRef.current = {
          workspace: focusedWsRef.current,
          workspaces: workspacesStateRef.current,
          entries: entriesRef.current,
          thread: focusedThreadRef.current,
          kind: focusedThreadKindRef.current,
        };
      }
      focusedWsRef.current = path;
      focusedThreadRef.current = null;
      setFocusedThread(null);
      focusedThreadKindRef.current = null;
      setFocusedThreadKind(null);
      setWorkspace(path);
      setModeWorkspace(null);
      setWorkspacesState((cur) => ({ ...cur, active: path }));
      workspaceHydratingRef.current = true;
      setWorkspaceHydrating(true);
      setEntries([{
        id: ++idRef.current,
        source: "system",
        text: `Loading workspace ${path.split("/").filter(Boolean).pop() ?? path}…`,
      }]);
    };
    const restoreSnapshot = () => {
      const snap = switchSnapshotRef.current;
      switchSnapshotRef.current = null;
      workspaceHydratingRef.current = false;
      setWorkspaceHydrating(false);
      if (!snap) return;
      focusedWsRef.current = snap.workspace;
      focusedThreadRef.current = snap.thread;
      focusedThreadKindRef.current = snap.kind;
      // Drop in-flight hydrates, including a threads callback that
      // resolves before the workspace effect cleanup runs.
      railEpochRef.current += 1;
      hydrateSeqRef.current += 1;
      suppressRailHydrateRef.current = true;
      setWorkspace(snap.workspace);
      setModeWorkspace(null);
      setWorkspacesState(snap.workspaces);
      setFocusedThread(snap.thread);
      setFocusedThreadKind(snap.kind);
      setEntries(snap.entries);
    };
    const offStart = onWorkspaceSwitching((path) => { applyPath(path); });
    const offFail = onWorkspaceSwitchFailed((_path, _previous, error) => {
      toast(`workspace switch failed: ${error}`, { err: true });
      restoreSnapshot();
      void fetch("/api/workspaces")
        .then((r) => (r.ok ? r.json() : null))
        .then((b) => {
          if (!b?.active) return;
          setWorkspacesState(b as Workspaces);
          if (!sameWorkspace(focusedWsRef.current, String(b.active))) {
            focusedWsRef.current = String(b.active);
            setWorkspace(String(b.active));
          }
        })
        .catch(() => { /* snapshot already restored the last painted state */ });
    });
    return () => { offStart(); offFail(); };
  }, []);

  // Issue 5 — paint chrome immediately on (re)load. WS hello can lag
  // by seconds when claude_code probes auth or another provider does
  // an opening handshake; we don't need to gate the workspace name,
  // mode/tab strip, or workspace-switcher on it. Fire HTTP fetches
  // for the cheap state in parallel right after mount; the WS hello
  // arrives later and reconciles (workspace is set-once-equal so no
  // re-render churn). Independent of WS lifecycle so we can mount
  // before the socket connects.
  useEffect(() => {
    let cancelled = false;
    const productEpoch = productEpochRef.current;
    const headers = { "Content-Type": "application/json" };
    void Promise.allSettled([
      fetch("/api/workspaces", { headers })
        .then((r) => r.ok ? r.json() : null)
        .then((b) => {
          if (cancelled || !b) return;
          setWorkspacesState(b as Workspaces);
          if (popoutBindRef.current) {
            const bound = popoutBindRef.current.workspace;
            if (b.active && !sameWorkspace(String(b.active), bound)) {
              popoutMismatchRef.current = true;
              setPopoutMismatch(true);
            } else {
              popoutMismatchRef.current = false;
              setPopoutMismatch(false);
              setWorkspace(bound);
            }
            return;
          }
          if (b.active) setWorkspace((cur) => cur || String(b.active));
        })
        .catch(() => { /* WS hello will fill it */ }),
      fetch("/api/mode", { headers })
        .then((r) => r.ok ? r.json() : null)
        .then((b) => {
          if (cancelled || !b) return;
          if (popoutBindRef.current && popoutMismatchRef.current) return;
          // /api/mode shape may differ from Mode — check before setting.
          if (b.tabs && Array.isArray(b.tabs)) {
            setMode(b as Mode);
            if ((b as Mode).product && productEpoch === productEpochRef.current) {
              applyProduct((b as Mode).product as ProductView);
            }
            const boundTab = popoutBindRef.current?.tabId;
            setActiveTab((cur) => boundTab ?? cur ?? defaultLandingTabId(b as Mode) ?? null);
          }
        })
        .catch(() => { /* WS hello will fill it */ }),
    ]);
    return () => { cancelled = true; };
  }, []);

  // Flipped true once the RailSocket is constructed. The
  // termWsApi adapter below reads this so its listener-attachment
  // useMemo recomputes after the socket is actually live. Without
  // this, `socketRef.current` is null on first render and any
  // listener attached then attaches against null and is silently
  // dropped.
  const [socketReady, setSocketReady] = useState(false);

  // WS adapter for the rail's PtyThreadSurface — exposes `send` +
  // `onMessage` filtered to `term.*` frames. Lives at App-level
  // because it wraps the singleton socketRef.
  const termWsApi = useMemo<TerminalWsApi | null>(() => {
    if (!socketReady) return null;
    return {
      send: (msg: Record<string, unknown>) => {
        const s = socketRef.current;
        if (!s) return;
        (s as unknown as { send: (m: Record<string, unknown>) => void }).send(msg);
      },
      onMessage: (handler: (msg: Record<string, unknown>) => void) => {
        const s = socketRef.current;
        if (!s) return () => { /* noop */ };
        return s.on((m) => {
          const type = String((m as { type?: unknown }).type ?? "");
          if (type.startsWith("term.")) handler(m as Record<string, unknown>);
        });
      },
    };
  }, [socketReady]);

  useEffect(() => {
    const s = new RailSocket();
    socketRef.current = s;
    setSocketReady(true);
    const off = s.on((msg: ServerMessage) => {
      if (
        msg.type === "RUN_STARTED" || msg.type === "RUN_FINISHED" || msg.type === "RUN_ERROR"
        || msg.type === "TOOL_CALL_START" || msg.type === "TOOL_CALL_RESULT"
        || msg.type === "orchestration_handoff"
      ) {
        window.dispatchEvent(new CustomEvent("sy:agent-activity"));
      }
      if (msg.type === "hello") {
        if (!helloMatchesPendingSwitch(msg.workspace, msg.switch_seq, msg.boot_id)) return;
        const bound = popoutBindRef.current;
        if (bound && !sameWorkspace(msg.workspace, bound.workspace)) {
          popoutMismatchRef.current = true;
          setPopoutMismatch(true);
          return;
        }
        if (bound) {
          popoutMismatchRef.current = false;
          setPopoutMismatch(false);
        }
        bindWebPolicy(msg.workspace, msg.web_policy);
        bindActPolicy(msg.workspace, msg.act_policy);
        // Just set the workspace; the [workspace] reset effect below
        // clears graph state on a change. (Calling setGraphData inside
        // this updater is a side-effect-in-reducer anti-pattern that
        // React doesn't run reliably — it left the prior workspace's
        // pages in the sidebar after a switch.)
        // Thread ref BEFORE setWorkspace: the workspace hydrate effect
        // reads focusedThreadRef synchronously when it fires. Kind is
        // resolved there too (from /api/threads) — reset it only when
        // the focused thread actually changed (reconnect keeps it).
        const prevWs = focusedWsRef.current;
        const switched = !!prevWs && !sameWorkspace(prevWs, msg.workspace);
        if ((msg.thread_id ?? null) !== focusedThreadRef.current) {
          focusedThreadKindRef.current = null;
          setFocusedThreadKind(null);
        }
        focusedThreadRef.current = msg.thread_id ?? null;
        setFocusedThread(msg.thread_id ?? null);
        setWorkspace(msg.workspace);
        focusedWsRef.current = msg.workspace;
        // Runs accepted while we were on the previous workspace stay
        // in runMeta; mark them foreign so TEXT_MESSAGE / tool frames
        // (runId only) cannot keep writing into this rail.
        for (const [id, meta] of runMetaRef.current) {
          if (meta.workspace && !sameWorkspace(meta.workspace, msg.workspace)) {
            foreignRunsRef.current.add(id);
          }
        }
        setMode(msg.mode);
        if (msg.product) applyProduct(msg.product);
        else if (msg.mode.product) applyProduct(msg.mode.product);
        setModeWorkspace(msg.workspace);
        void refreshEmbedSettings();
        setWorkspacesState(msg.workspaces);
        setActiveTab((cur) => popoutBindRef.current?.tabId ?? cur ?? defaultLandingTabId(msg.mode) ?? null);
        setSelectionLocal(msg.selection);   // restore persisted selection
        const text = `connected · ${msg.workspace} · mode: ${msg.mode.name} · ${msg.mode.tabs.length} tabs`;
        if (switched) {
          // Drop the previous workspace's live bubbles immediately —
          // waiting for hydrate left a window where foreign deltas
          // matched leftover messageIds and kept streaming.
          setEntries([{ id: ++idRef.current, source: "system", text }]);
        } else {
          setEntries((prev) => {
            const kept = dropWikiHealthEntries(prev, msg.mode);
            // Belt-and-braces: don't append another "connected …" line if
            // the previous entry was already an identical one (covers
            // sequential reconnects after a daemon restart).
            const last = kept[kept.length - 1];
            if (last && last.source === "system" && last.text === text) return kept;
            return [...kept, { id: ++idRef.current, source: "system", text }];
          });
        }
        // First-install product tour (once per machine; /walkthrough re-runs).
        // If nothing will auto-start, release the first-run gate now;
        // otherwise the tour's own onClose releases it.
        if (!walkthroughAutoTriedRef.current) {
          walkthroughAutoTriedRef.current = true;
          if (popoutBindRef.current) {
            setWalkthroughSettled(true);
          } else {
            void maybeAutoStartWalkthrough(() => setWalkthroughOpen(true))
              .then((scheduled) => { if (!scheduled) setWalkthroughSettled(true); });
          }
        }
        const stillHydrating = msg.hydrating === true;
        workspaceHydratingRef.current = stillHydrating;
        setWorkspaceHydrating(stillHydrating);
        settleWorkspaceSwitch(msg.workspace, stillHydrating);
        if (!stillHydrating) switchSnapshotRef.current = null;
        const tid = focusedThreadRef.current;
        if (tid) {
          void fetch(`/api/rail/events?limit=1&thread_id=${encodeURIComponent(tid)}`)
            .then((r) => (r.ok ? r.json() : null))
            .then((body: { run_progress?: unknown; run_steers?: unknown[] } | null) => {
              if (!body || focusedThreadRef.current !== tid) return;
              const snap = parseProgress(body.run_progress);
              const steers = (body.run_steers ?? []).map(parseSteer).filter((s): s is SteerMsg => s != null);
              setRunStrip((prev) => reduceStrip(prev, {
                type: "hydrate",
                threadId: tid,
                snap: mergeHydrateSnap(prev.snap, snap),
                steers,
              }));
            })
            .catch(() => { /* older daemon — strip stays as-is */ });
        }
      } else if (msg.type === "notice") {
        if (msg.workspace && !sameWorkspace(msg.workspace, focusedWsRef.current)) return;
        if (msg.run_id && (
          foreignRunsRef.current.has(msg.run_id)
          || (runMetaRef.current.has(msg.run_id) && !belongsToFocusedRail(msg.run_id))
        )) return;
        if (msg.thread_id && msg.thread_id !== focusedThreadRef.current) return;
        setEntries((e) => [
          ...e,
          { id: ++idRef.current, source: "notice", text: msg.text, kind: msg.kind },
        ]);
      } else if (msg.type === "shared_message") {
        if (msg.thread_id !== focusedThreadRef.current) return;
        const text = msg.text;
        if (!text) return;
        if (msg.kind === "assistant") {
          setEntries((e) => [
            ...e,
            {
              id: ++idRef.current,
              source: "assistant",
              text,
              run_id: `shared-${msg.seq ?? "x"}`,
              done: true,
            },
          ]);
          void fetch("/api/thread-sync/status").then(async (response) => {
            if (!response.ok) return;
            const status = await response.json() as { member_id?: string };
            if (shouldSpeakShared({
              senderKind: msg.sender_kind,
              invokedBy: msg.invoked_by,
              selfId: status.member_id,
            })) {
              speakIfLive(text);
            }
          }).catch(() => undefined);
        } else {
          setEntries((e) => [...e, { id: ++idRef.current, source: "user", text }]);
        }
      } else if (msg.type === "shared_agent_confirm") {
        if (msg.thread_id !== focusedThreadRef.current) return;
        setEntries((e) => [
          ...e,
          {
            id: ++idRef.current,
            source: "notice",
            text: `Confirm invoke @${msg.name || "agent"}: ${msg.hint || "Invoking runs on your model and uses your token quota."}`,
            kind: "chat",
          },
        ]);
      } else if (msg.type === "group_draft") {
        if (msg.thread_id !== focusedThreadRef.current) return;
        if (msg.text) {
          setEntries((e) => [
            ...e,
            { id: ++idRef.current, source: "notice", text: `Draft for group: ${msg.text}`, kind: "chat" },
          ]);
        }
      } else if (msg.type === "selection_state") {
        // Echo of our own broadcast OR change from another connected client.
        // Ignore a stale page echo just after the user closed the modal —
        // that race reopened Atlas docs.
        const incoming = msg.selection as { kind?: string } | null;
        if (
          incoming?.kind === "page"
          && Date.now() - selectionClosedAt.current < 1200
        ) {
          return;
        }
        setSelectionLocal(msg.selection);
      } else if (msg.type === "thread_focused") {
        // Another client (or our own POST, echoed; or a `!cmd` that
        // spawned a shell thread) moved the daemon's focus. Our own
        // switches set the ref before POSTing, so the echo no-ops
        // here; a genuinely foreign switch re-hydrates. Ignore a
        // focus event stamped for a workspace we are not showing.
        if (msg.workspace && !sameWorkspace(msg.workspace, focusedWsRef.current)) {
          return;
        }
        if (msg.thread_id !== focusedThreadRef.current) {
          focusedThreadRef.current = msg.thread_id;
          setFocusedThread(msg.thread_id);
          focusedThreadKindRef.current = msg.kind ?? "structured-agent";
          setFocusedThreadKind(msg.kind ?? "structured-agent");
          hydrateThreadRef.current(msg.thread_id);
        }
      } else if (msg.type === "orchestration_handoff") {
        window.dispatchEvent(new CustomEvent("sy:orch-handoff", { detail: msg }));
      } else if (msg.type === "RUN_STARTED") {
        // Learn the run's thread FIRST — later frames carry only runId,
        // and a mid-run switch to this thread needs the mapping even if
        // the run isn't focused right now.
        runMetaRef.current.set(msg.runId, {
          threadId: msg.threadId,
          workspace: msg.workspace,
          provider: msg.provider,
          hideFromRail: Boolean(msg.hide_from_rail),
        });
        if (runMetaRef.current.size > 512) {
          const oldest = runMetaRef.current.keys().next().value;
          if (oldest !== undefined) runMetaRef.current.delete(oldest);
        }
        // Rail is per-workspace: drop runs that belong to another
        // workspace. With no entry created here, their later message/
        // tool events (matched by runId) find no row and are ignored.
        if (msg.workspace && !sameWorkspace(msg.workspace, focusedWsRef.current)) {
          foreignRunsRef.current.add(msg.runId);
          return;
        }
        // Investigators post findings JSON to the blackboard. Keep that
        // off the parent rail; Agent Space / the expander still have it.
        noteVoiceRun({ kind: "start", runId: msg.runId, threadId: msg.threadId });
        if (msg.hide_from_rail) return;
        if (focusedThreadRef.current === null) {
          // During a workspace hydrate the destination thread is not
          // known yet — do not adopt a background RUN_STARTED.
          if (workspaceHydratingRef.current) return;
          // Our own dispatch on a fresh rail lazily created this
          // thread server-side — adopt it. No re-hydrate: we're
          // already live on an empty transcript. Chat runs only ever
          // start on structured-agent threads.
          focusedThreadRef.current = msg.threadId;
          setFocusedThread(msg.threadId);
          focusedThreadKindRef.current = "structured-agent";
          setFocusedThreadKind("structured-agent");
        } else if (msg.threadId !== focusedThreadRef.current) {
          // Same workspace, different thread — streams to its own
          // transcript only (the dashboard's business, not the rail's).
          return;
        }
        setEntries((prev) => [
          ...prev,
          {
            id: ++idRef.current,
            source: "assistant",
            run_id: msg.runId,
            message_id: null,
            text: "",
            done: false,
            meta: `${msg.provider} · ${msg.model}`,
          },
        ]);
      } else if (msg.type === "TEXT_MESSAGE_START") {
        if (!belongsToFocusedRail(msg.runId)) return;
        setEntries((prev) => {
          // First message of a run claims the empty placeholder bubble
          // RUN_STARTED created; later segments (prose after a tool
          // call) get their own bubble — mirrors how the persisted
          // event log splits assistant prose at tool boundaries.
          for (let i = prev.length - 1; i >= 0; i--) {
            const e = prev[i]!;
            if (e.source === "assistant" && e.run_id === msg.runId) {
              if (!e.done && !e.message_id && e.text === "") {
                const updated = { ...e, message_id: msg.messageId };
                return [...prev.slice(0, i), updated, ...prev.slice(i + 1)];
              }
              break;
            }
          }
          return [
            ...prev,
            {
              id: ++idRef.current,
              source: "assistant",
              run_id: msg.runId,
              message_id: msg.messageId,
              text: "",
              done: false,
            },
          ];
        });
      } else if (msg.type === "TEXT_MESSAGE_CONTENT") {
        if (typeof msg.delta === "string") {
          noteVoiceRun({ kind: "delta", runId: msg.runId, delta: msg.delta });
        }
        if (!belongsToFocusedRail(msg.runId)) return;
        if (typeof msg.delta === "string") noteAssistantDelta(msg.delta);
        setEntries((prev) => {
          // Find the assistant entry for this messageId (almost always
          // the last one). Foreign runs never opened a message, so
          // their deltas fall through harmlessly.
          for (let i = prev.length - 1; i >= 0; i--) {
            const e = prev[i]!;
            if (e.source === "assistant" && e.message_id === msg.messageId) {
              // Streamed deltas sometimes arrive with no whitespace
              // between a sentence-ending punctuation and the next
              // capitalized word ("parallel.Now let me…"). Insert a
              // single space at that specific boundary.
              const sep =
                e.text.length > 0 &&
                /[.!?]$/.test(e.text) &&
                /^[A-Z]/.test(msg.delta)
                  ? " "
                  : "";
              const updated = { ...e, text: e.text + sep + msg.delta };
              return [...prev.slice(0, i), updated, ...prev.slice(i + 1)];
            }
          }
          // Mid-stream join: the user switched onto this run's thread
          // AFTER its TEXT_MESSAGE_START went by (or hydration wiped
          // the live bubble). Open a bubble lazily so the rest of the
          // segment lands instead of vanishing.
          if (belongsToFocusedRail(msg.runId)) {
            return [
              ...prev,
              {
                id: ++idRef.current,
                source: "assistant",
                run_id: msg.runId,
                message_id: msg.messageId,
                text: msg.delta,
                done: false,
              },
            ];
          }
          return prev;
        });
      } else if (msg.type === "TEXT_MESSAGE_END") {
        // Segment closed (tool call incoming, or end of stream) —
        // stop this bubble's streaming cursor. The run-level wrap-up
        // (token meta, error notices) arrives with RUN_FINISHED/ERROR.
        if (!belongsToFocusedRail(msg.runId)) return;
        noteAssistantSegmentEnd();
        setEntries((prev) =>
          prev.map((e) =>
            e.source === "assistant" && e.message_id === msg.messageId
              ? { ...e, done: true }
              : e,
          ),
        );
      } else if (msg.type === "reasoning") {
        // Chain-of-thought for a segment → a collapsible entry. Same
        // foreign/other-thread guard as streamed text so background
        // runs don't leak into the focused rail.
        if (belongsToFocusedRail(msg.runId)) {
          setEntries((prev) => [
            ...prev,
            { id: ++idRef.current, source: "reasoning", text: msg.text, run_id: msg.runId },
          ]);
        }
      } else if (msg.type === "RUN_FINISHED") {
        noteVoiceRun({ kind: "end", runId: msg.runId });
        const finished = runMetaRef.current.get(msg.runId);
        if (!finished?.threadId || finished.threadId === focusedThreadRef.current) {
          window.dispatchEvent(new CustomEvent("sy:permissions-changed"));
        }
        const meta = runMetaRef.current.get(msg.runId);
        const wasForeign = foreignRunsRef.current.delete(msg.runId);
        const otherThread = meta?.threadId !== focusedThreadRef.current;
        if (wasForeign || otherThread) {
          // A background run (other workspace or other thread)
          // completed — surface a toast with a jump-back. Shell
          // exits are routine; don't toast those.
          if (meta && meta.provider !== "pty") {
            pushToast({
              text: "background run finished",
              jump: { workspace: meta.workspace, threadId: meta.threadId },
            });
          }
          return;
        }
        setEntries((prev) => {
          for (let i = prev.length - 1; i >= 0; i--) {
            const e = prev[i]!;
            if (e.source === "assistant" && e.run_id === msg.runId) {
              const meta = msg.output_tokens
                ? `${e.meta ?? ""} · ${msg.output_tokens} tok`
                : e.meta;
              const updated = { ...e, done: true, meta };
              return [...prev.slice(0, i), updated, ...prev.slice(i + 1)];
            }
          }
          return prev;
        });
      } else if (msg.type === "RUN_ERROR") {
        noteVoiceRun({ kind: "end", runId: msg.runId });
        const failed = runMetaRef.current.get(msg.runId);
        if (!failed?.threadId || failed.threadId === focusedThreadRef.current) {
          window.dispatchEvent(new CustomEvent("sy:permissions-changed"));
        }
        const meta = runMetaRef.current.get(msg.runId);
        const wasForeign = foreignRunsRef.current.delete(msg.runId);
        if (wasForeign || meta?.threadId !== focusedThreadRef.current) {
          // Background failure — worth a louder toast than success.
          if (meta && meta.provider !== "pty" && msg.code !== "cancelled") {
            pushToast({
              text: `background run failed (${msg.code})`,
              err: true,
              jump: { workspace: meta.workspace, threadId: meta.threadId },
            });
          }
          return;
        }
        setEntries((prev) => {
          // Mark the in-flight assistant entries as done; append the error.
          const next = prev.map((e) =>
            e.source === "assistant" && e.run_id === msg.runId
              ? { ...e, done: true }
              : e,
          );
          return [
            ...next,
            {
              id: ++idRef.current,
              source: "notice",
              text: `agent error (${msg.code}): ${msg.message}`,
              kind: null,
            },
          ];
        });
      } else if (msg.type === "TOOL_CALL_START") {
        if (!belongsToFocusedRail(msg.runId)) return;
        setEntries((prev) => [
          ...prev,
          {
            id: ++idRef.current,
            source: "tool",
            run_id: msg.runId,
            tool_id: msg.toolCallId,
            name: msg.toolCallName,
            input: {},
          },
        ]);
      } else if (msg.type === "TOOL_CALL_ARGS") {
        if (!belongsToFocusedRail(msg.runId)) return;
        setEntries((prev) => {
          // The daemon delivers the complete input as one JSON frame;
          // parse it into the tool entry. (A streaming-args provider
          // would need delta accumulation here — none exists today.)
          for (let i = prev.length - 1; i >= 0; i--) {
            const e = prev[i]!;
            if (e.source === "tool" && e.tool_id === msg.toolCallId) {
              let input = e.input;
              try {
                input = JSON.parse(msg.delta) as Record<string, unknown>;
              } catch {
                // partial frame — keep what we have
              }
              const updated = { ...e, input };
              return [...prev.slice(0, i), updated, ...prev.slice(i + 1)];
            }
          }
          return prev;
        });
      } else if (msg.type === "public_write") {
        const mount = msg.mount || "";
        window.dispatchEvent(new CustomEvent("sy:public-write", { detail: { mount } }));
      } else if (msg.type === "TOOL_CALL_RESULT") {
        if (!belongsToFocusedRail(msg.runId)) return;
        setEntries((prev) => {
          // Patch the matching tool entry in place with its result.
          for (let i = prev.length - 1; i >= 0; i--) {
            const e = prev[i]!;
            if (e.source === "tool" && e.tool_id === msg.toolCallId) {
              const updated = { ...e, result: { ok: msg.ok, summary: msg.content } };
              return [...prev.slice(0, i), updated, ...prev.slice(i + 1)];
            }
          }
          return prev;
        });
      } else if (msg.type === "graph_progress") {
        const gp = msg as {
          message?: string; done?: boolean; workspace?: string;
        };
        // Ignore progress for a different workspace (hover-prefetch).
        if (gp.workspace && focusedWsRef.current && gp.workspace !== focusedWsRef.current) {
          return;
        }
        window.dispatchEvent(new CustomEvent("sy:graph-progress", {
          detail: gp,
        }));
      } else if (msg.type === "run_progress") {
        const snap = parseProgress(msg);
        if (snap && (!focusedThreadRef.current || snap.thread_id === focusedThreadRef.current)) {
          setRunStrip((prev) => reduceStrip(
            prev.threadId ? prev : { ...prev, threadId: snap.thread_id },
            { type: "progress", snap },
          ));
        }
      } else if (msg.type === "run_steer") {
        const steer = parseSteer(msg);
        if (steer && (!focusedThreadRef.current || steer.thread_id === focusedThreadRef.current)) {
          setRunStrip((prev) => reduceStrip(
            prev.threadId ? prev : { ...prev, threadId: steer.thread_id },
            { type: "steer", steer },
          ));
          setEntries((prev) => {
            const i = prev.findIndex((e) => e.source === "steer" && e.steer_id === steer.id);
            if (i >= 0) {
              const cur = prev[i] as Extract<RailEntry, { source: "steer" }>;
              const next = prev.slice();
              const locked = cur.status === "delivered" || cur.status === "not_delivered";
              next[i] = { ...cur, status: locked ? cur.status : steer.status, text: steer.text };
              return next;
            }
            return [...prev, {
              id: ++idRef.current,
              source: "steer" as const,
              text: steer.text,
              steer_id: steer.id,
              run_id: steer.run_id,
              status: steer.status,
            }];
          });
        }
      } else if (msg.type === "preview_open") {
        const previewMsg = msg as unknown as { server_id?: string | null };
        queuePreviewFocus({ serverId: previewMsg.server_id ?? null });
        switchToKindRef.current?.("live-preview");
      } else if (msg.type === "files_changed") {
        setFilesVersion((v) => v + 1);
        // Proxied Graph/Agents panels listen for this to soft-refetch /embed/*.
        window.dispatchEvent(new CustomEvent("sy:files-changed"));
      } else if (msg.type === "artifact") {
        // Zen never auto-switches: the pulse badge is the way through.
        // A long agent run (background) shows a toast with an Open
        // button. Only a short request in Power mode switches the tab,
        // so a quick "plot X" still lands on the plot.
        if (uiModeRef.current === "zen") {
          setZenArtifact({
            kind: msg.kind,
            label: msg.label,
            selection: msg.selection ?? null,
          });
          return;
        }
        if (msg.background) {
          pushToast({
            text: "agent made " + msg.label,
            openKind: msg.kind,
            openSelection: msg.selection ?? null,
          }, 15000);
          return;
        }
        if (msg.selection) setSelection(msg.selection);
        switchToKindRef.current?.(msg.kind);
      } else if (msg.type === "workspace.merged" || msg.type === "workspace.split") {
        // D2/D4 completion ruling: toast with an Open button, never
        // an auto-switch. Long TTL — the build ran for minutes and
        // the user may only glance back now.
        const m = msg as unknown as { name?: string; path?: string };
        const verb = msg.type === "workspace.merged" ? "merge" : "split";
        pushToast({
          text: `${verb} done — "${m.name ?? "workspace"}" is ready`,
          switchTo: m.path,
        }, 30000);
      } else if (msg.type === "split.proposal") {
        // Agent-driven split gesture: land the user on the graph's
        // split review surface with the proposal pre-highlighted.
        const pages = (msg as unknown as { pages?: string[] }).pages ?? [];
        if (pages.length > 0) {
          switchToKindRef.current("graph");
          window.setTimeout(() => {
            window.dispatchEvent(new CustomEvent("sy:split-proposal", {
              detail: { pages },
            }));
          }, 200);
          pushToast({
            text: `split proposal: ${pages.length} pages highlighted on the graph — review & confirm there`,
          }, 15000);
        }
      } else if (msg.type === "rail_cleared") {
        // /clear-rail-history wiped the workspace's rail DB — every
        // thread is gone. Drop the transcript + paging state AND the
        // focused thread (the next turn creates a fresh one).
        setEntries([]);
        setOldestEventId(null);
        setHasMoreHistory(false);
        focusedThreadRef.current = null;
        setFocusedThread(null);
        focusedThreadKindRef.current = null;
        setFocusedThreadKind(null);
      } else if (msg.type === "daemon.shutdown") {
        // Another window (or /quit here) stopped the daemon. Show the
        // stopped overlay and stop reconnecting into a dead socket.
        setStopped({ reason: msg.reason });
        socketRef.current?.close();
      } else if (msg.type === "decision.review") {
        // Heartbeat drafted a charter amendment — drop the review
        // card into the rail. Dedupe by id: the same proposal can
        // arrive via broadcast AND the pending-refetch on reload.
        setEntries((prev) =>
          prev.some((e) => e.source === "decision" && e.dec_id === msg.id)
            ? prev
            : [
              ...prev,
              {
                id: ++idRef.current,
                source: "decision",
                dec_id: msg.id,
                text: msg.text,
                project: msg.project,
                charter_path: msg.charter_path,
                proposal: msg.proposal,
                state: "pending",
              },
            ],
        );
      } else if (msg.type === "wiki_health.review") {
        if (msg.workspace && !sameWorkspace(msg.workspace, focusedWsRef.current)) return;
        setEntries((prev) =>
          prev.some((e) => e.source === "wiki_health" && e.wh_id === msg.id)
            ? prev
            : [
              ...prev,
              {
                id: ++idRef.current,
                source: "wiki_health",
                wh_id: msg.id,
                summary: msg.summary,
                cap: msg.cap,
                runs_today: msg.runs_today,
                state: "pending",
              },
            ],
        );
      } else if (msg.type === "wiki_health.review_resolved") {
        setEntries((prev) =>
          prev.map((e) =>
            e.source === "wiki_health" && e.wh_id === msg.id
              ? {
                ...e,
                state: msg.decision === "approve" ? "approved"
                  : msg.decision === "dismiss" ? "dismissed" : "resolved",
              }
              : e,
          ),
        );
      } else if (msg.type === "curate_cap.review") {
        if (msg.workspace && !sameWorkspace(msg.workspace, focusedWsRef.current)) return;
        setEntries((prev) =>
          prev.some((e) => e.source === "curate_cap" && e.cc_id === msg.id)
            ? prev
            : [
              ...prev,
              {
                id: ++idRef.current,
                source: "curate_cap",
                cc_id: msg.id,
                args: msg.args,
                cap: msg.cap,
                used_today: msg.used_today,
                usage: msg.usage,
                state: "pending",
              },
            ],
        );
      } else if (msg.type === "curate_cap.review_resolved") {
        setEntries((prev) =>
          prev.map((e) =>
            e.source === "curate_cap" && e.cc_id === msg.id
              ? {
                ...e,
                state: msg.status === "started" ? "started"
                  : msg.status === "stopped" ? "stopped" : "replaced",
              }
              : e,
          ),
        );
      } else if (msg.type === "wiki_health.status") {
        window.dispatchEvent(new CustomEvent("sy:wiki-health", { detail: msg }));
      } else if (msg.type === "decision.review_resolved") {
        setEntries((prev) =>
          prev.map((e) =>
            e.source === "decision" && e.dec_id === msg.id
              ? { ...e, state: msg.decision === "accept" ? "accepted" : "dismissed" }
              : e,
          ),
        );
      } else if (msg.type === "page_proposal_review" || msg.type === "page_proposal_queued") {
        // Page proposals live in the Reviews tab only — never the rail.
        if (msg.workspace && !sameWorkspace(msg.workspace, focusedWsRef.current)) return;
        window.dispatchEvent(new CustomEvent("sy:proposal-queued"));
      } else if (msg.type === "page_proposal_resolved") {
        window.dispatchEvent(new CustomEvent("sy:proposal-resolved"));
      } else if (msg.type === "provider_retry_offer") {
        // A run failed on a transient/capacity/billing error; offer a
        // one-click retry on another keyed provider (#12). Dedupe by id.
        setEntries((prev) =>
          prev.some((e) => e.source === "provider_retry" && e.retry_id === msg.id)
            ? prev
            : [
              ...prev,
              {
                id: ++idRef.current,
                source: "provider_retry",
                retry_id: msg.id,
                failed_label: msg.failed_label,
                code: msg.code,
                message: msg.message,
                alternatives: msg.alternatives,
                state: "pending",
              },
            ],
        );
      } else if (msg.type === "micro_edit.feedback") {
        const m = msg as {
          id?: string;
          rung_used?: string;
          provider?: string;
          model?: string;
          original_text?: string;
        };
        const fid = String(m.id ?? "");
        if (fid) {
          setEntries((prev) => {
            if (prev.some(
              (e) => e.source === "micro_edit_feedback" && e.feedback_id === fid,
            )) {
              return prev;
            }
            return [
              ...prev,
              {
                id: ++idRef.current,
                source: "micro_edit_feedback",
                feedback_id: fid,
                rung_used: String(m.rung_used ?? "trivial"),
                provider: String(m.provider ?? ""),
                model: String(m.model ?? ""),
                original_text: String(m.original_text ?? ""),
                state: "pending",
              },
            ];
          });
        }
      } else if (msg.type === "local_models.check_prompt") {
        const message = String(
          (msg as { message?: string }).message
          ?? "Check for newer local models?",
        );
        setEntries((prev) => {
          if (prev.some((e) => e.source === "local_models_check" && e.state === "pending")) {
            return prev;
          }
          return [
            ...prev,
            {
              id: ++idRef.current,
              source: "local_models_check",
              message,
              state: "pending",
            },
          ];
        });
      } else if (msg.type === "local_models.discovery") {
        const discovery = (msg as { discovery?: Record<string, unknown> }).discovery
          ?? {};
        setEntries((prev) => [
          ...prev,
          {
            id: ++idRef.current,
            source: "local_models_discovery",
            discovery: discovery as Extract<
              import("./rail/Rail").RailEntry,
              { source: "local_models_discovery" }
            >["discovery"],
            state: "pending",
          },
        ]);
      } else if (msg.type === "provider_retry_resolved") {
        setEntries((prev) =>
          prev.map((e) =>
            e.source === "provider_retry" && e.retry_id === msg.id
              ? { ...e, state: msg.provider ? "retried" : "dismissed", chosen: msg.provider }
              : e,
          ),
        );
      } else if (msg.type === "web_policy") {
        applyWebPolicy(msg);
      } else if (msg.type === "act_policy") {
        applyActPolicy(msg);
      } else if (msg.type === "permission_request") {
        // Agent's PreToolUse hook (claude-code) is asking the user to
        // approve a tool call that isn't on the static allowlist.
        // Cards owned by the FOCUSED thread drop inline into the
        // transcript; everything else — external CLI sessions (bench
        // runs, scripts) and background threads — goes to the pinned
        // strip so parallel sessions can't bleed into the open
        // conversation as if they were part of it.
        const perm = {
          id: ++idRef.current,
          source: "permission" as const,
          req_id: msg.req_id,
          provider: msg.provider,
          tool: msg.tool,
          tool_input: msg.tool_input,
          pattern: msg.pattern,
          run_id: msg.run_id,
          origin: msg.origin ?? null,
          origin_path: msg.origin_path ?? null,
          protected: Boolean(msg.protected),
          state: "pending" as const,
        };
        permGenRef.current += 1;
        permArrivedRef.current.set(String(msg.req_id), permGenRef.current);
        if (msg.thread_id && msg.thread_id === focusedThreadRef.current) {
          setEntries((prev) => [...prev, perm]);
        } else {
          setOtherPerms((prev) => [...prev, perm]);
        }
      } else if (msg.type === "permission_resolved") {
        permGenRef.current += 1;
        permResolvedRef.current.set(String(msg.req_id), permGenRef.current);
        // "skip" = a muted source's card was cleared — drop it silently
        // (no approved/denied flash; the user didn't judge it).
        if (msg.decision === "skip") {
          setOtherPerms((prev) => prev.filter((e) => e.req_id !== msg.req_id));
          setEntries((prev) =>
            prev.filter((e) => !(e.source === "permission" && e.req_id === msg.req_id)),
          );
        } else {
          // Flip the matching dialog to its settled state and let it
          // linger one render tick before pruning, so the user can
          // see the verdict acknowledged in place. Strip cards prune
          // themselves after a beat — they have no transcript to
          // linger in.
          const settled =
            msg.decision === "approve" ? ("approved" as const) : ("denied" as const);
          setEntries((prev) =>
            prev.map((e) =>
              e.source === "permission" && e.req_id === msg.req_id
                ? { ...e, state: settled }
                : e,
            ),
          );
          setOtherPerms((prev) =>
            prev.map((e) => (e.req_id === msg.req_id ? { ...e, state: settled } : e)),
          );
          window.setTimeout(() => {
            setOtherPerms((prev) => prev.filter((e) => e.req_id !== msg.req_id));
          }, 2500);
        }
        window.dispatchEvent(new CustomEvent("sy:permissions-changed"));
      } else if (msg.type === "sql.run") {
        // `!sql` — stash so cold Table tab drains on mount (only the
        // active tab is rendered).
        const m = msg as { query?: unknown; command_id?: unknown };
        const query = String(m.query ?? "");
        const commandId =
          m.command_id != null && String(m.command_id) ? String(m.command_id) : undefined;
        if (query) {
          const detail = { query, command_id: commandId };
          stashSql(detail);
          switchToKindRef.current?.("duckdb");
          window.setTimeout(() => {
            window.dispatchEvent(new CustomEvent("sy:sql-run", {
              detail,
            }));
          }, 0);
        }
      } else if (msg.type === "formula.run") {
        // `!fn` / sheet_set_formula — stash for cold Sheet tab.
        const m = msg as {
          formula?: unknown;
          cell?: unknown;
          writes?: unknown;
          command_id?: unknown;
        };
        const writes = Array.isArray(m.writes) ? m.writes : null;
        const formula = String(m.formula ?? "");
        const cell = m.cell != null ? String(m.cell) : undefined;
        const commandId =
          m.command_id != null && String(m.command_id) ? String(m.command_id) : undefined;
        if (writes?.length || formula) {
          const detail = writes?.length
            ? {
                writes: writes as { cell: string; formula: string }[],
                command_id: commandId,
              }
            : { formula, cell, command_id: commandId };
          stashFormula(detail);
          switchToKindRef.current?.("univer");
          window.setTimeout(() => {
            window.dispatchEvent(new CustomEvent("sy:formula-run", {
              detail,
            }));
          }, 50);
        }
      } else if (msg.type === "sheet.values") {
        const m = msg as {
          values?: unknown;
          origin?: unknown;
          command_id?: unknown;
        };
        const values = Array.isArray(m.values) ? m.values : [];
        const origin = String(m.origin ?? "agent");
        const commandId =
          m.command_id != null && String(m.command_id) ? String(m.command_id) : undefined;
        if (values.length) {
          const detail = {
            values: values as (string | number | boolean | null)[][],
            origin,
            command_id: commandId,
          };
          stashSheetValues(detail);
          switchToKindRef.current?.("univer");
          window.setTimeout(() => {
            window.dispatchEvent(new CustomEvent("sy:sheet-values", {
              detail,
            }));
          }, 50);
        }
      } else if (msg.type === "sheet.select") {
        const range = String((msg as { range?: unknown }).range ?? "");
        if (range) {
          stashSheetSelect(range);
          switchToKindRef.current?.("univer");
          window.setTimeout(() => {
            window.dispatchEvent(new CustomEvent("sy:sheet-select", {
              detail: { range },
            }));
          }, 50);
        }
      } else if (msg.type === "plot.show") {
        const m = msg as { id?: unknown; name?: unknown; command_id?: unknown };
        const id = String(m.id ?? "");
        const name = String(m.name ?? id);
        const commandId =
          m.command_id != null && String(m.command_id) ? String(m.command_id) : undefined;
        if (id) {
          const detail = { id, name, command_id: commandId };
          stashPlotShow(detail);
          setSelection({ kind: "plot", id, name });
          switchToKindRef.current?.("vega");
          window.setTimeout(() => {
            window.dispatchEvent(new CustomEvent("sy:plot-show", {
              detail,
            }));
          }, 50);
        }
      } else if (msg.type === "sketch.show") {
        const m = msg as {
          sketch_id?: unknown;
          slide_index?: unknown;
          name?: unknown;
          command_id?: unknown;
        };
        const sketchId = m.sketch_id != null ? String(m.sketch_id) : "";
        const slideIndex = typeof m.slide_index === "number" ? m.slide_index : null;
        const name = m.name != null ? String(m.name) : sketchId;
        const commandId =
          m.command_id != null && String(m.command_id) ? String(m.command_id) : undefined;
        stashSketchShow({
          sketch_id: sketchId || null,
          slide_index: slideIndex,
          name,
          command_id: commandId,
        });
        if (sketchId) {
          setSelection({ kind: "sketch", id: sketchId, name: name || sketchId });
        }
        switchToKindRef.current?.("sketch");
        window.setTimeout(() => {
          window.dispatchEvent(new CustomEvent("sy:sketch-show", {
            detail: {
              sketch_id: sketchId || null,
              slide_index: slideIndex,
              name,
              command_id: commandId,
            },
          }));
        }, 50);
      } else if (msg.type === "thread.titled") {
        // The background auto-titler named a thread — nudge the
        // ThreadBar so the label updates without a manual refresh.
        window.dispatchEvent(new CustomEvent("sy:thread-titled", {
          detail: { thread_id: msg.thread_id, title: msg.title },
        }));
      } else if (msg.type === "thread.project_changed") {
        // /project verb or the picker chip (possibly in another tab)
        // rebound a thread — refresh the ThreadBar chip + rows.
        window.dispatchEvent(new CustomEvent("sy:threads-changed"));
      } else if (msg.type === "thread.archived" || msg.type === "threads.purged") {
        // Removed threads: refresh the switcher; if the focused
        // thread went away without a follow-up thread_focused (last
        // thread archived), clear the rail rather than show a ghost.
        window.dispatchEvent(new CustomEvent("sy:threads-changed"));
        const gone = msg.type === "thread.archived"
          ? [msg.thread_id]
          : msg.thread_ids;
        if (focusedThreadRef.current && gone.includes(focusedThreadRef.current)) {
          onResetRef.current?.();
        }
      } else if (msg.type === "open_comms") {
        const focus = (tries: number) => {
          if (switchToKindRef.current?.("comms")) return;
          if (tries > 0) window.setTimeout(() => focus(tries - 1), 60);
        };
        focus(10);
        window.dispatchEvent(new CustomEvent("sy:comms-review"));
      } else if (msg.type === "comms.review") {
        window.dispatchEvent(new CustomEvent("sy:comms-review"));
      } else if (msg.type === "open_report") {
        // A capable model built a rich HTML report — hand the id to the
        // Report tab (it loads regardless) and focus the tab. The tab was
        // just added to mode.tabs by the preceding hello, but React state
        // may not have settled this tick, so retry the focus briefly
        // until switch-by-kind finds it.
        if (msg.workspace && !sameWorkspace(msg.workspace, focusedWsRef.current)) return;
        notifyReportOpen(String(msg.report_id || ""), String(msg.title || "Report"));
        if (msg.background || uiModeRef.current === "zen") {
          pushToast({
            text: "report ready: " + String(msg.title || "Report"),
            openKind: "report",
          }, 15000);
          return;
        }
        const focus = (tries: number) => {
          if (switchToKindRef.current?.("report")) return;
          if (tries > 0) window.setTimeout(() => focus(tries - 1), 60);
        };
        focus(10);
      } else if (msg.type === "open_reviews") {
        // /reviews or the agent's open_reviews tool re-added the Reviews
        // tab. It arrived via the preceding hello; retry the switch
        // briefly until React settles it in.
        if (msg.workspace && !sameWorkspace(msg.workspace, focusedWsRef.current)) return;
        const focus = (tries: number) => {
          if (switchToKindRef.current?.("report")) return;
          if (tries > 0) window.setTimeout(() => focus(tries - 1), 60);
        };
        focus(10);
      } else if (msg.type === "open_intro") {
        // /intro (or the first-install seed) added the Intro tab — focus
        // it. Like open_report, the tab arrived via the preceding hello,
        // so retry the switch briefly until React settles it in.
        const focus = (tries: number) => {
          if (switchToKindRef.current?.("intro")) return;
          if (tries > 0) window.setTimeout(() => focus(tries - 1), 60);
        };
        focus(10);
      } else if (msg.type === "open_history") {
        window.dispatchEvent(new CustomEvent("sy:history-refresh"));
        const focus = (tries: number) => {
          if (switchToKindRef.current?.("history")) return;
          if (tries > 0) window.setTimeout(() => focus(tries - 1), 60);
        };
        focus(10);
      } else if (msg.type === "thread.revived") {
        window.dispatchEvent(new CustomEvent("sy:threads-changed"));
      } else if (msg.type === "open_html_deck") {
        const m = msg as { slug?: string; title?: string; revision?: string };
        if (m.slug) {
          // Stash + event so the lazy HtmlDeckTab still picks up the
          // show if it mounts after this message (first package click).
          notifyHtmlDeckOpen(m.slug, m.title || m.slug, m.revision);
          if ((msg as { background?: boolean }).background || uiModeRef.current === "zen") {
            pushToast({
              text: "slideshow ready: " + (m.title || m.slug),
              openKind: "html-deck",
            }, 15000);
            return;
          }
          const focus = (tries: number) => {
            if (switchToKindRef.current?.("html-deck")) return;
            if (tries > 0) window.setTimeout(() => focus(tries - 1), 60);
          };
          focus(10);
        }
      } else if (msg.type === "open_report_doc") {
        const m = msg as { slug?: string; title?: string };
        if (m.slug) {
          notifyReportDocOpen(m.slug, m.title || m.slug);
          const focus = (tries: number) => {
            if (switchToKindRef.current?.("report-doc")) return;
            if (tries > 0) window.setTimeout(() => focus(tries - 1), 60);
          };
          focus(10);
        }
      } else if (msg.type === "open_worksheet") {
        // SheetTab listens for sy:open-worksheet and applies snapshot.
        const m = msg as { slug?: string; title?: string; snapshot?: unknown };
        window.dispatchEvent(new CustomEvent("sy:open-worksheet", {
          detail: m,
        }));
        const focus = (tries: number) => {
          if (switchToKindRef.current?.("univer")) return;
          if (tries > 0) window.setTimeout(() => focus(tries - 1), 60);
        };
        focus(10);
      } else if (msg.type === "open_thrusters") {
        // Settings easter egg armed the Hopper tab — focus it.
        const focus = (tries: number) => {
          if (switchToKindRef.current?.("thrusters")) return;
          if (tries > 0) window.setTimeout(() => focus(tries - 1), 60);
        };
        focus(10);
      } else if (msg.type === "open_walkthrough") {
        setWalkthroughOpen(true);
      } else if (msg.type === "nav") {
        // /verb dispatched from the daemon: switch to the right tab,
        // apply selection if provided, and breadcrumb on the rail.
        const ok = switchToKindRef.current?.(msg.tab_kind);
        if (msg.payload?.selection !== undefined) {
          // null is meaningful — clear selection. Skip undefined to
          // avoid clobbering when the verb chose not to set selection.
          setSelection(msg.payload.selection ?? null);
        }
        setEntries((e) => [
          ...e,
          {
            id: ++idRef.current,
            source: "system",
            text: ok
              ? `→ ${msg.label}  ·  ${msg.tab_kind}`
              : `→ ${msg.label}  ·  no '${msg.tab_kind}' tab in this mode`,
          },
        ]);
      }
    });
    return () => {
      off();
      s.close();
      socketRef.current = null;
      setSocketReady(false);
    };
  }, []);

  // Per-workspace GraphData cache. Switching back to a workspace
  // we've already loaded paints the graph instantly from the cache;
  // a background refresh kicks in to pick up agent / external edits.
  // Invalidated on files_changed for the currently-active workspace
  // only (handled via filesVersion + the active-key check below).
  const graphCacheRef = useRef<Map<string, GraphData>>(new Map());
  const lastFilesVersionRef = useRef<number>(0);

  // The WorkspaceSwitcher hover-prefetch dispatches
  // `sy:graph-prefetched` with the foreign workspace's GraphData;
  // seed the cache here so a subsequent click paints instantly
  // (no fetch round-trip, no JSON parse).
  useEffect(() => {
    const onPrefetched = (ev: Event) => {
      const detail = (ev as CustomEvent<{ workspace: string; data: GraphData }>).detail;
      if (!detail?.workspace || !detail?.data) return;
      graphCacheRef.current.set(detail.workspace, detail.data);
    };
    window.addEventListener("sy:graph-prefetched", onPrefetched);
    return () => window.removeEventListener("sy:graph-prefetched", onPrefetched);
  }, []);

  // Reset graph state whenever the active workspace changes, so the
  // sidebar/graph never show the previous workspace's pages while the
  // new one's fetch is in flight (or fails because it has no wiki). The
  // fetch effect below then repaints from cache or the network.
  useEffect(() => {
    setGraphData(null);
    setGraphError(null);
    window.dispatchEvent(new CustomEvent("sy:graph-progress", {
      detail: { message: "Loading graph from cache…", done: false },
    }));
  }, [workspace]);

  // Graph tab's "Retry" affordance (timeout / build failure) → re-run
  // the fetch effect below.
  useEffect(() => {
    const onReload = () => {
      setGraphError(null);
      setGraphReloadTick((t) => t + 1);
    };
    window.addEventListener("sy:graph-reload", onReload);
    return () => window.removeEventListener("sy:graph-reload", onReload);
  }, []);

  // Page proposals are a Reviews-tab backlog, not rail cards. Keep
  // the tab in mode.json via the daemon; the tab hydrates itself.
  useEffect(() => {
    if (!workspace) return;
    void loadWebPolicy(workspace);
  }, [workspace]);

  useEffect(() => {
    if (!workspace) return;
    let cancelled = false;
    void (async () => {
      try {
        const r = await fetch("/api/proposals/pending");
        if (!r.ok || cancelled) return;
        const body = (await r.json()) as { proposals?: unknown[] };
        if ((body.proposals ?? []).length > 0) {
          window.dispatchEvent(new CustomEvent("sy:proposal-queued"));
        }
      } catch { /* best-effort */ }
    })();
    return () => { cancelled = true; };
  }, [workspace]);

  // Poll active runs so the rail can mark run-blocks live vs done +
  // drive the focus-switcher. Cheap in-memory read on the daemon.
  useEffect(() => {
    let cancelled = false;
    const tick = async () => {
      try {
        const r = await fetch("/api/runs/active");
        if (!r.ok) return;
        const body = (await r.json()) as { runs?: ActiveRun[] };
        if (cancelled) return;
        const runs = body.runs ?? [];
        activeRunsRef.current = runs;
        setActiveRuns(runs);
        const ids = new Set<string>();
        for (const run of runs) if (run.run_id) ids.add(run.run_id);
        setActiveRunIds((prev) => {
          // Keep the same Set reference when unchanged (stable memo input).
          if (prev.size === ids.size && [...ids].every((x) => prev.has(x))) return prev;
          return ids;
        });
      } catch { /* transient — try again next tick */ }
    };
    void tick();
    const h = window.setInterval(() => void tick(), 2000);
    return () => { cancelled = true; window.clearInterval(h); };
  }, []);

  useEffect(() => {
    if (!workspace) return;
    void loadWebPolicy(workspace);
  }, [workspace]);

  useEffect(() => {
    if (!workspace) return;
    let cancelled = false;

    const cache = graphCacheRef.current;
    const cached = cache.get(workspace);

    // If filesVersion bumped (file edit broadcast), the cache for the
    // *currently active* workspace is stale — drop it before the
    // hit/miss check so we don't paint stale data after a change.
    if (filesVersion !== lastFilesVersionRef.current) {
      cache.delete(workspace);
      lastFilesVersionRef.current = filesVersion;
    }

    const fresh = cache.get(workspace);
    if (fresh) {
      // Instant paint from cache; refresh in the background so an
      // agent's recent edits land within a beat.
      setGraphData(fresh);
      applyTypePalette(fresh, document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark");
    }

    // Request THIS workspace's graph explicitly (?workspace=<abs-path>)
    // rather than the daemon's "currently active" one. Two switches in
    // quick succession used to let the previous workspace's data land +
    // cache under the new workspace's key; pinning the request to the
    // path this effect is for makes the response deterministic, and the
    // `cancelled` guard drops a superseded in-flight fetch. A timeout
    // aborts a hung build so the tab can offer a retry instead of
    // spinning forever.
    const ctrl = new AbortController();
    const timer = window.setTimeout(() => ctrl.abort(), 30_000);
    loadGraph<GraphData>(workspace, { signal: ctrl.signal })
      .then((d) => {
        if (cancelled) return;
        cache.set(workspace, d);
        setGraphData(d);
        applyTypePalette(d, document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark");
      })
      .catch((e: Error) => {
        if (cancelled || cached) return;
        setGraphError(
          e.name === "AbortError"
            ? "graph build timed out — retry"
            : e.message,
        );
        // The "no wiki / viewer.sh build failed" prompt is DERIVED from
        // graphError (see noWikiAction below) and pinned in the rail —
        // NOT pushed as an entry, which races with rail re-hydration
        // (a reconnect/restart re-hydrates and wipes the entry).
      })
      .finally(() => window.clearTimeout(timer));
    return () => {
      cancelled = true;
      ctrl.abort();
      window.clearTimeout(timer);
    };
  }, [workspace, filesVersion, graphReloadTick]);

  useEffect(() => {
    const refresh = () => {
      const data = graphDataRef.current;
      if (!data) return;
      const theme = document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
      applyTypePalette(data, theme);
      applyMetaOntologyChrome(document, data);
      const session = getCeEmbedSession();
      const st = session.getState();
      if (st.status === "ready") applyTypePalette(st.data, theme);
    };
    const obs = new MutationObserver(refresh);
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => obs.disconnect();
  }, []);

  /** Rail wikilinks ([[target]] in assistant prose) → open the page
   *  in the Graph tab's doc modal. Resolution is fuzzy: exact node
   *  id, path stem, or title — model-authored links vary in shape. */
  useEffect(() => {
    const onOpenWiki = (ev: Event) => {
      const detail = (ev as CustomEvent<{ target?: string; prefer?: string }>).detail;
      const target = String(detail?.target ?? "").trim();
      // A caller already reading a page (the Editor preview) asks to
      // stay put; without this, Power mode would bounce every wikilink
      // click over to the Graph tab's doc modal.
      const prefer = detail?.prefer === "markdown" ? "markdown" : null;
      const g = graphDataRef.current;
      if (!target) return;
      if (!g) {
        toast("Wiki graph is still loading — try that link again in a moment.");
        return;
      }
      const tl = target.split("#")[0].toLowerCase().replace(/\.md$/, "");
      const stem = tl.split("/").pop() ?? tl;
      const bareTitle = (t: string) => t.replace(/^\[[^\]]+\]\s+/, "").toLowerCase();
      const nodes = g.nodes ?? [];
      const hit =
        nodes.find((n) => n.id.toLowerCase() === tl)
        ?? nodes.find((n) => {
          const nid = n.id.toLowerCase();
          return nid === stem || nid.endsWith(`/${stem}`);
        })
        ?? nodes.find((n) => (n.title ?? "").toLowerCase() === tl)
        ?? nodes.find((n) => bareTitle(n.title ?? "") === tl || bareTitle(n.title ?? "") === stem);
      if (!hit) {
        // Say so. A dead wikilink that does nothing at all is
        // indistinguishable from a broken click handler.
        toast(`No wiki page matches “${target}”.`, { err: true });
        return;
      }
      const page = g.pages[hit.id];
      setSelection({ kind: "page", id: hit.id, path: page?.path ?? hit.id });
      // Zen: docs open in the right-pane Editor (the graph doc modal
      // is suppressed there); Power keeps the modal-on-graph flow.
      switchToKindRef.current?.(
        prefer ?? (uiModeRef.current === "zen" ? "markdown" : "graph"),
      );
    };
    window.addEventListener("sy:open-wiki-page", onOpenWiki);
    // Library / Report iframes are sandboxed; [[wikilink]] clicks
    // postMessage {type:'sy-open-wiki', target} from the child.
    const onMsg = (ev: MessageEvent) => {
      // A same-origin wiki message is accepted only from this window.
      // Sandboxed report and library frames post from an opaque origin;
      // accept those only from a direct child iframe. The Hopper frame is
      // marked and must never open a wiki page, including after it has
      // navigated onto this app's origin.
      if (ev.source === window) {
        if (ev.origin !== window.location.origin) return;
      } else {
        if (ev.origin !== "null" || !ev.source) return;
        let owned = false;
        for (const frame of document.querySelectorAll("iframe")) {
          if (frame.contentWindow !== ev.source) continue;
          if (frame.hasAttribute("data-hopper-frame")) return;
          owned = frame.hasAttribute("sandbox");
          break;
        }
        if (!owned) return;
      }
      const d = ev.data;
      if (!d || typeof d !== "object") return;
      if ((d as { type?: string }).type !== "sy-open-wiki") return;
      const target = String((d as { target?: string }).target || "").trim();
      if (!target || target.length > 200) return;
      onOpenWiki(new CustomEvent("sy:open-wiki-page", { detail: { target } }));
    };
    window.addEventListener("message", onMsg);
    return () => {
      window.removeEventListener("sy:open-wiki-page", onOpenWiki);
      window.removeEventListener("message", onMsg);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  /** CE wiki-view / graph-modal vault cites → dedicated Editor tab.
   *  Contract: `window.__syOpenVault({path, name})` or
   *  `CustomEvent('sy:open-vault-source', {detail})`. Prefer a real
   *  user markdown tab per file (idempotent); fall back to the
   *  standing Editor + selection if the API is unavailable. */
  useEffect(() => {
    installSyHostMarker();
    const openVault = async (detail?: VaultSourceDetail) => {
      const raw = String(detail?.path || detail?.name || "").trim();
      const path = vaultExtractedPath(raw);
      if (!path) {
        toast("No vault source path to open.", { err: true });
        return;
      }
      const name = String(detail?.name || path.split("/").pop() || path);
      try {
        const r = await fetch("/api/tabs/vault-doc", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path, name }),
        });
        if (r.ok) {
          const b = (await r.json()) as { tab?: TabSpec };
          const tab = b.tab;
          if (tab?.id) {
            setMode((cur) =>
              cur.tabs.some((t) => t.id === tab.id)
                ? cur
                : { ...cur, tabs: [...cur.tabs, tab] },
            );
            setActiveTab(tab.id);
            setZenSurface(tab.id);
            return;
          }
        }
      } catch { /* daemon down — fall through */ }
      // Fallback: reuse the standing Editor tab + selection.
      setSelection({ kind: "page", id: path, path });
      switchToKindRef.current?.("markdown");
    };
    const onOpenVault = (ev: Event) => {
      const detail = (ev as CustomEvent<VaultSourceDetail>).detail;
      void openVault(detail);
    };
    window.__syOpenVault = (detail) => { void openVault(detail); };
    window.addEventListener("sy:open-vault-source", onOpenVault);
    return () => {
      window.removeEventListener("sy:open-vault-source", onOpenVault);
      if (window.__syOpenVault) delete window.__syOpenVault;
    };
  }, [setSelection]);

  /** A new workspace gets a fresh CE embed session (Power remounts the
   *  sidebar per workspace too; this covers Zen, which has none). */
  useEffect(() => () => { resetCeEmbedSession(); }, [workspace]);

  /** CE's sidebar + graph.js still write `#page=<id>` to window.location.hash
   *  when the user clicks. Translate that into a selection-layer dispatch. */
  useEffect(() => {
    const onHash = () => {
      const m = window.location.hash.match(/^#page=([^&]+)$/);
      if (m) {
        const id = decodeURIComponent(m[1]);
        const page = graphDataRef.current?.pages[id];
        if (page) {
          setSelection({ kind: "page", id, path: page.path });
          // Power: route to the Graph tab so the doc modal opens.
          // The modal's slideshow button creates an HTML slideshow
          // rather than entering Sketch deck-mode.
          // Zen: a graph node click opens the doc in the right-pane
          // Editor instead (artifacts-on-the-right applies to
          // navigation too; the doc modal stays Power-only).
          switchToKindRef.current?.(
            uiModeRef.current === "zen" ? "markdown" : "graph",
          );
        }
      }
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, [setSelection]);

  /** Highlight the active row in CE's page sidebar regardless of which
   *  tab is active. Modal/graph effects live in CeAtlasEmbed (they can
   *  only fire when the Graph canvas is mounted). */
  useEffect(() => {
    if (!graphData) return;
    if (!selection || selection.kind !== "page") return;
    try { window.Sidebar?.setActive(selection.id); } catch { /* ignore */ }
  }, [selection, graphData]);

  /** One-shot tips to drop into the rail the first time the user opens
   *  certain tabs. Tips don't persist across sessions — they're soft
   *  affordances, not user-configurable settings. */
  const shownTipsRef = useRef<Set<string>>(new Set());
  useEffect(() => {
    if (!activeTab) return;
    const kind = mode.tabs.find((t) => t.id === activeTab)?.kind;
    if (kind === "duckdb" && !shownTipsRef.current.has("duckdb-starters")) {
      shownTipsRef.current.add("duckdb-starters");
      setEntries((prev) => [
        ...prev,
        {
          id: ++idRef.current,
          source: "notice",
          kind: null,
          text: "tip · SQL starter pills in the Table tab are editable. Click ✎ Edit starters to manage them by hand, or just ask me — \"add a starter that shows pages with degree > 10\" — and I'll add the pill via my add_duckdb_starters tool. Saved per workspace under .workbench/state/duckdb-starters.json.",
        },
      ]);
    }
  }, [activeTab, mode]);

  /** Global notice channel for non-tab UI to inject helper text into
   *  the rail (e.g. the "New…" tab affordance in TabStrip). Also
   *  re-dispatches `sy:rail-focus` so the input takes focus right
   *  after the message lands. */
  useEffect(() => {
    const onSystemTip = (ev: Event) => {
      const detail = (ev as CustomEvent<{ text: string; focus?: boolean }>).detail;
      if (!detail || !detail.text) return;
      setEntries((prev) => [
        ...prev,
        { id: ++idRef.current, source: "notice", kind: null, text: detail.text },
      ]);
      if (detail.focus) {
        // Defer to next tick so the new entry is in the DOM before
        // the rail tries to scroll-to-bottom on focus.
        window.setTimeout(() => {
          window.dispatchEvent(new CustomEvent("sy:rail-focus"));
        }, 0);
      }
    };
    window.addEventListener("sy:rail-system-tip", onSystemTip);
    return () => window.removeEventListener("sy:rail-system-tip", onSystemTip);
  }, []);

  /** Graph modal slideshow button: the vanilla modal POSTs
   *  /api/slideshows/from-md itself and dispatches this event with
   *  the new package slug so React can stash + focus the Slideshow
   *  tab. Distinct from `sy:open-html-deck` (HtmlDeckTab's own
   *  listener) so we do not re-dispatch. */
  useEffect(() => {
    const onOpenAsSlideshow = (ev: Event) => {
      const detail = (ev as CustomEvent<{ slug?: string; title?: string }>).detail;
      if (!detail?.slug) return;
      notifyHtmlDeckOpen(detail.slug, detail.title || detail.slug);
      switchToKindRef.current?.("html-deck");
      try { window.Modal?.close(); } catch { /* modal may not be mounted */ }
      setFilesVersion((v) => v + 1);
    };
    window.addEventListener("sy:open-as-slideshow", onOpenAsSlideshow);
    return () => window.removeEventListener("sy:open-as-slideshow", onOpenAsSlideshow);
  }, []);

  /** Cross-boundary bridge for the graph modal's per-table "↗ Sheet"
   *  buttons. The modal walks every <table> in the rendered body
   *  and dispatches this event with the parsed 2D values + an
   *  origin breadcrumb; we set the table-data selection + flip
   *  the active tab to Sheet. */
  useEffect(() => {
    const onOpenAsSheet = (ev: Event) => {
      const detail = (ev as CustomEvent<{ origin: string; values: (string | number | null)[][] }>).detail;
      if (!detail || !Array.isArray(detail.values)) return;
      setSelection({
        kind: "table-data",
        origin: detail.origin || "graph-modal",
        values: detail.values,
      });
      switchToKindRef.current?.("univer");
      // Don't call window.Modal.close() — closing the doc modal
      // (CeAtlasEmbed watches it) nulls selection back to null,
      // which clobbers the table-data we just set. The modal stays
      // open behind the now-active Sheet tab and the user can dismiss
      // it on next visit.
    };
    window.addEventListener("sy:open-as-sheet", onOpenAsSheet);
    return () => window.removeEventListener("sy:open-as-sheet", onOpenAsSheet);
  }, [setSelection]);

  /** Cross-boundary tab-switch hatch. Used by vanilla-JS callers
   *  (graph modal's ↗ Plot button etc.) that have an existing
   *  context and just need React to flip to a different tab kind
   *  without setting a selection. */
  useEffect(() => {
    const onSwitchTab = (ev: Event) => {
      const detail = (ev as CustomEvent<{ kind: string }>).detail;
      if (!detail || !detail.kind) return;
      switchToKindRef.current?.(detail.kind);
    };
    window.addEventListener("sy:switch-tab-kind", onSwitchTab);
    return () => window.removeEventListener("sy:switch-tab-kind", onSwitchTab);
  }, []);

  /** Rail-row `↗` jump button → Agents tab + auto-expand that run. */
  useEffect(() => {
    const onJump = (ev: Event) => {
      const detail = (ev as CustomEvent<{ run_id: string }>).detail;
      if (!detail?.run_id) return;
      switchToKindRef.current?.("agents");
      window.setTimeout(() => {
        window.dispatchEvent(new CustomEvent("sy:expand-run", {
          detail: { run_id: detail.run_id },
        }));
      }, 200);
    };
    window.addEventListener("sy:open-agents-run", onJump);
    return () => window.removeEventListener("sy:open-agents-run", onJump);
  }, []);

  const onSubmit = (text: string, opts: {
    n: number; preference?: number; threadId?: string | null; workspace?: string | null;
  }): boolean => {
    if (workspaceHydratingRef.current) {
      toast("Workspace is still loading.");
      return false;
    }
    if (/^\/permissions\b/i.test(text.trim())) {
      window.dispatchEvent(new CustomEvent("sy:open-settings", {
        detail: { section: "permissions" },
      }));
      return true;
    }
    const aimed = opts.threadId || "";
    if (!aimed || aimed === focusedThreadRef.current) {
      setEntries((e) => [...e, { id: ++idRef.current, source: "user", text }]);
    }
    const payload: {
      type: "user_input"; text: string; n?: number; preference?: number;
      thread_id?: string; workspace?: string;
    } = { type: "user_input", text };
    // Explicit N is an advanced override. Missing / 0 / 1 → Auto.
    if (opts.n >= 2) payload.n = opts.n;
    if (typeof opts.preference === "number") payload.preference = opts.preference;
    if (opts.threadId) payload.thread_id = opts.threadId;
    if (opts.workspace) payload.workspace = opts.workspace;
    socketRef.current?.send(payload);
    return true;
  };

  useEffect(() => {
    const onSend = (event: Event) => {
      const text = String((event as CustomEvent<{ text?: string }>).detail?.text || "");
      if (text.trim()) onSubmit(text, { n: 1 });
    };
    window.addEventListener("sy:send-user-input", onSend);
    return () => window.removeEventListener("sy:send-user-input", onSend);
  }, []);

  /** Drop displayed rail entries to match the daemon-side reset.
   *  The on-disk rail log is untouched — older turns stay searchable
   *  via recall_rail. The next turn opens a FRESH thread, so the
   *  focused thread is cleared too (RUN_STARTED adopts the new one). */
  const onReset = useCallback(() => {
    setEntries([]);
    setOldestEventId(null);
    setHasMoreHistory(false);
    focusedThreadRef.current = null;
    setFocusedThread(null);
    focusedThreadKindRef.current = null;
    setFocusedThreadKind(null);
  }, []);
  // Stable handle for the once-mounted WS handler (thread.archived /
  // threads.purged may need to clear a now-gone focused thread).
  const onResetRef = useRef(onReset);
  useEffect(() => { onResetRef.current = onReset; }, [onReset]);

  // Monotonic hydration token: a slow response from a superseded
  // hydrate (rapid thread switching) must not clobber the newer one.
  const hydrateSeqRef = useRef(0);

  /** Re-offer undecided permission cards. They are in-memory
   *  server-side (they settle within the hook's long-poll), so thread
   *  switches and reloads would otherwise lose them: focused-thread
   *  cards re-land in the transcript, the rest refresh the pinned
   *  "outside this thread" strip. */
  const refreshPendingPerms = useCallback((tid: string | null, seq: number) => {
    const startedGen = permGenRef.current;
    const arrivedGen = (reqId: string) => permArrivedRef.current.get(reqId) ?? 0;
    const resolvedGen = (reqId: string) => permResolvedRef.current.get(reqId) ?? 0;
    void fetch("/api/permission/pending")
      .then((r) => (r.ok ? r.json() : null))
      .then((b: {
        pending: {
          req_id: string; provider: string; tool: string;
          tool_input: Record<string, unknown>; pattern: string;
          run_id: string | null; thread_id: string | null;
          origin: string | null; origin_path: string | null;
        }[];
      } | null) => {
        if (!b?.pending || seq !== hydrateSeqRef.current) return;
        const toEntry = (p: (typeof b.pending)[number]) => ({
          id: ++idRef.current,
          source: "permission" as const,
          req_id: p.req_id,
          provider: p.provider,
          tool: p.tool,
          tool_input: p.tool_input,
          pattern: p.pattern,
          run_id: p.run_id,
          origin: p.origin,
          origin_path: p.origin_path,
          state: "pending" as const,
        });
        const mine = tid ? b.pending.filter((p) => p.thread_id === tid) : [];
        const others = b.pending.filter((p) => !tid || p.thread_id !== tid);
        setOtherPerms((prev) => mergePendingPermissions(
          prev, others.map(toEntry), startedGen, arrivedGen, resolvedGen,
        ));
        setEntries((prev) => {
          const local = prev.filter(
            (e): e is Extract<RailEntry, { source: "permission" }> => e.source === "permission",
          );
          const merged = mergePendingPermissions(
            local, mine.map(toEntry), startedGen, arrivedGen, resolvedGen,
          );
          const mergedIds = new Set(merged.map((e) => e.req_id));
          const kept = prev.filter((e) => e.source !== "permission" || mergedIds.has(e.req_id));
          const present = new Set(
            kept
              .filter((e) => e.source === "permission")
              .map((e) => (e as Extract<RailEntry, { source: "permission" }>).req_id),
          );
          return [...kept, ...merged.filter((e) => !present.has(e.req_id))];
        });
      })
      .catch(() => { /* older daemon — nothing to re-offer */ });
  }, []);

  /** Load one thread's transcript into the rail (thread switch, other
   *  clients' thread_focused, workspace open). Imperative — live
   *  adoption of a just-created thread deliberately does NOT re-fetch,
   *  so the in-flight bubbles survive. */
  const hydrateThread = useCallback((tid: string | null) => {
    const seq = ++hydrateSeqRef.current;
    const epoch = railEpochRef.current;
    // Keep permission cards already on screen. A pending snapshot that
    // returns later re-offers anything this hydrate has not seen yet.
    setEntries((prev) => prev.filter((e) => e.source === "permission"));
    setOldestEventId(null);
    setRunStrip(reduceStrip(EMPTY_STRIP, { type: "hydrate", threadId: tid, snap: null, steers: [] }));
    if (!tid) {
      setHasMoreHistory(false);
      refreshPendingPerms(null, seq);
      return;
    }
    setHasMoreHistory(true);
    fetch(`/api/rail/events?limit=50&thread_id=${encodeURIComponent(tid)}`)
      .then((r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return r.json();
      })
      .then((body: { events: RailEvent[]; run_progress?: unknown; run_steers?: unknown[] }) => {
        if (seq !== hydrateSeqRef.current || epoch !== railEpochRef.current) return;
        const hydrated = hydrateEvents(body.events);
        const steers = (body.run_steers ?? []).map(parseSteer).filter((s): s is SteerMsg => s != null);
        const steerEntries: RailEntry[] = [];
        for (const s of steers) {
          if (hydrated.some((e) => e.source === "steer" && e.steer_id === s.id)) continue;
          steerEntries.push({
            id: ++idRef.current,
            source: "steer",
            text: s.text,
            steer_id: s.id,
            run_id: s.run_id,
            status: s.status,
          });
        }
        setEntries((prev) => [
          ...hydrated,
          ...steerEntries,
          ...prev.filter((e) => e.source === "permission"),
        ]);
        setRunStrip((prev) => reduceStrip(prev, {
          type: "hydrate",
          threadId: tid,
          snap: parseProgress(body.run_progress),
          steers,
        }));
        if (body.events.length > 0) {
          setOldestEventId(body.events[0]!.event_id);
          setHasMoreHistory(body.events.length >= 50);
        } else {
          setHasMoreHistory(false);
        }
        // Re-offer undecided permission cards for this thread + refresh
        // the out-of-thread strip.
        refreshPendingPerms(tid, seq);
        // Re-offer undecided charter-amendment cards (D9) — they are
        // workspace-level and disk-backed, so every hydration (thread
        // switch, reload, workspace open) appends the outstanding
        // ones after the transcript. Dedupe by dec_id.
        void fetch("/api/decisions/pending")
          .then((r) => (r.ok ? r.json() : null))
          .then((b: {
            decisions: {
              id: string; text: string; project: string | null;
              charter_path: string; proposal: string;
            }[];
          } | null) => {
            if (!b || seq !== hydrateSeqRef.current) return;
            if (!b.decisions?.length) return;
            setEntries((prev) => [
              ...prev,
              ...b.decisions
                .filter((d) => !prev.some(
                  (e) => e.source === "decision" && e.dec_id === d.id,
                ))
                .map((d) => ({
                  id: ++idRef.current,
                  source: "decision" as const,
                  dec_id: d.id,
                  text: d.text,
                  project: d.project,
                  charter_path: d.charter_path,
                  proposal: d.proposal,
                  state: "pending" as const,
                })),
            ]);
          })
          .catch(() => { /* older daemon — no cards to re-offer */ });
        void fetch("/api/mode")
          .then((r) => (r.ok ? r.json() : null))
          .then((modeBody: Mode | null) => {
            if (seq !== hydrateSeqRef.current) return null;
            if (!shouldFetchWikiHealthPending(modeBody)) return null;
            return fetch("/api/wiki-health/pending");
          })
          .then((r) => (r && r.ok ? r.json() : null))
          .then((b: { pending: WikiHealthReview[] } | null) => {
            if (!b || seq !== hydrateSeqRef.current) return;
            if (!Array.isArray(b.pending) || !b.pending.length) return;
            setEntries((prev) => [
              ...prev,
              ...b.pending
                .filter((d) => !prev.some(
                  (e) => e.source === "wiki_health" && e.wh_id === d.id,
                ))
                .map((d) => ({
                  id: ++idRef.current,
                  source: "wiki_health" as const,
                  wh_id: d.id,
                  summary: d.summary,
                  cap: d.cap,
                  runs_today: d.runs_today,
                  state: "pending" as const,
                })),
            ]);
          })
          .catch(() => { /* older daemon — no wiki health card */ });
        void fetch("/api/curate-cap/pending")
          .then((r) => (r.ok ? r.json() : null))
          .then((b: { pending: CurateCapReview[] } | null) => {
            if (!b || seq !== hydrateSeqRef.current) return;
            if (!Array.isArray(b.pending) || !b.pending.length) return;
            setEntries((prev) => [
              ...prev,
              ...b.pending
                .filter((d) => !prev.some(
                  (e) => e.source === "curate_cap" && e.cc_id === d.id,
                ))
                .map((d) => ({
                  id: ++idRef.current,
                  source: "curate_cap" as const,
                  cc_id: d.id,
                  args: d.args,
                  cap: d.cap,
                  used_today: d.used_today,
                  usage: d.usage,
                  state: "pending" as const,
                })),
            ]);
          })
          .catch(() => { /* older daemon — no curate cap card */ });
      })
      .catch((e: Error) => {
        if (seq !== hydrateSeqRef.current || epoch !== railEpochRef.current) return;
        setHasMoreHistory(false);
        setEntries((prev) => [{
          id: ++idRef.current,
          source: "notice",
          kind: null,
          text: `Couldn't load thread history: ${e.message}. Live messages will still appear.`,
        }, ...prev.filter((e) => e.source === "permission")]);
      });
  }, [refreshPendingPerms]);
  // Ref for the once-mounted socket handler (thread_focused arrives
  // there); always points at the latest callback.
  const hydrateThreadRef = useRef(hydrateThread);
  useEffect(() => { hydrateThreadRef.current = hydrateThread; });
  const onSwitchThreadRef = useRef<(tid: string, kind: string) => void>(() => {});
  useEffect(() => {
    const onJoined = (event: Event) => {
      const detail = (event as CustomEvent<{ threadId?: string; kind?: string }>).detail;
      const tid = String(detail?.threadId || "").trim();
      if (!tid) return;
      onSwitchThreadRef.current(tid, detail?.kind || "structured-agent");
    };
    window.addEventListener("sy:thread-joined", onJoined);
    return () => window.removeEventListener("sy:thread-joined", onJoined);
  }, []);

  /** Switcher click: move the rail (and the daemon's focus) to `tid`.
   *  Sessions are per-thread server-side, so the thread we leave stays
   *  continuable. */
  const onSwitchThread = useCallback((tid: string, kind: string) => {
    if (tid === focusedThreadRef.current) return;
    // Background-on-switch: if the thread we're leaving still has
    // live runs, say so (with a jump-back) instead of letting them
    // silently vanish from view.
    const leaving = focusedThreadRef.current;
    if (leaving) {
      const still = activeRunsRef.current.filter(
        (r) => r.thread_id === leaving && r.provider !== "pty" &&
          (!r.status || ["running", "planning", "merging"].includes(r.status)),
      );
      if (still.length > 0) {
        pushToast({
          text: `${still.length} run${still.length === 1 ? "" : "s"} continue in background`,
          jump: { threadId: leaving, kind: focusedThreadKindRef.current ?? undefined },
        });
      }
    }
    focusedThreadRef.current = tid;
    setFocusedThread(tid);
    focusedThreadKindRef.current = kind;
    setFocusedThreadKind(kind);
    hydrateThread(tid);
    void fetch("/api/threads/focus", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ thread_id: tid }),
    }).catch(() => { /* daemon down — reconnect hello resyncs */ });
  }, [hydrateThread]);
  useEffect(() => { onSwitchThreadRef.current = onSwitchThread; }, [onSwitchThread]);

  /** "+ New thread" / "+ shell": fresh thread, focused on both sides.
   *  For `interactive-pty` the daemon just creates the row; the pty
   *  surface spawns the shell on its first `term.attach`. */
  const onNewThread = useCallback(async (
    kind: "structured-agent" | "interactive-pty" = "structured-agent",
  ) => {
    try {
      const r = await fetch("/api/threads/new", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind }),
      });
      if (!r.ok) return;
      const body = (await r.json()) as { thread_id: string; kind: string };
      focusedThreadRef.current = body.thread_id;
      setFocusedThread(body.thread_id);
      focusedThreadKindRef.current = body.kind;
      setFocusedThreadKind(body.kind);
      setEntries([]);
      setOldestEventId(null);
      setHasMoreHistory(false);
    } catch { /* daemon down */ }
  }, []);

  useEffect(() => {
    const onMore = (event: Event) => {
      const section = String(
        (event as CustomEvent<{ section?: string }>).detail?.section || "",
      ).trim();
      if (!section) return;
      void (async () => {
        await onNewThread();
        try {
          const r = await fetch(
            `/api/prompts/expand?section=help&name=${encodeURIComponent(section)}`,
          );
          const body = await r.json().catch(() => ({})) as {
            ok?: boolean; prompt?: string; error?: string;
          };
          if (body.ok && body.prompt) {
            onSubmit(body.prompt, { n: 1 });
            return;
          }
          window.dispatchEvent(new CustomEvent("sy:rail-system-tip", {
            detail: {
              text: body.error || "Could not load that help prompt.",
              focus: true,
            },
          }));
        } catch {
          window.dispatchEvent(new CustomEvent("sy:rail-system-tip", {
            detail: { text: "Could not load that help prompt.", focus: true },
          }));
        }
      })();
    };
    const onOpenPrompts = () => {
      void (async () => {
        try {
          await fetch("/api/prompts/ensure", { method: "POST" });
        } catch { /* Editor still tries to read the seed text */ }
        setSelection({
          kind: "page",
          id: "switchbay-config/prompts.jsonl",
          path: "switchbay-config/prompts.jsonl",
        });
        switchToKindRef.current?.("markdown");
      })();
    };
    const onOpenHelp = (event: Event) => {
      const topic = String(
        (event as CustomEvent<{ topic?: string }>).detail?.topic || "",
      ).trim();
      setHelpTopic(topic || null);
      setHelpOpen(true);
    };
    window.addEventListener("sy:settings-more-info", onMore);
    window.addEventListener("sy:open-help", onOpenHelp);
    window.addEventListener("sy:open-prompts-file", onOpenPrompts);
    return () => {
      window.removeEventListener("sy:settings-more-info", onMore);
      window.removeEventListener("sy:open-help", onOpenHelp);
      window.removeEventListener("sy:open-prompts-file", onOpenPrompts);
    };
  }, [onNewThread, onSubmit, setSelection]);

  /** Jump to a thread that may live in another workspace (dashboard
   *  panel rows, background-run toasts). Same-workspace jumps go
   *  through the normal switcher; cross-workspace jumps activate the
   *  workspace first and then focus the thread — the resulting hello
   *  + thread_focused broadcasts drive the UI from there. */
  const jumpToThread = useCallback(async (
    wsPath: string | undefined, tid: string, kind?: string,
  ) => {
    if (wsPath && wsPath !== focusedWsRef.current) {
      try {
        const switched = await switchWorkspace(wsPath, { current: focusedWsRef.current });
        if (!switched.ok) return;
        await fetch("/api/threads/focus", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ thread_id: tid }),
        });
      } catch { /* daemon down */ }
      return;
    }
    onSwitchThread(tid, kind ?? "structured-agent");
  }, [onSwitchThread]);

  /** Agent Dashboard workspace row / run pill → switch workspace
   *  (and thread when known), then open that workspace's Agents tab. */
  useEffect(() => {
    const onJumpWs = (ev: Event) => {
      const d = (ev as CustomEvent<{
        workspace?: string; thread_id?: string | null; provider?: string;
        openAgents?: boolean;
      }>).detail;
      if (!d?.workspace) return;
      const kind = d.provider === "pty" ? "interactive-pty" : "structured-agent";
      const openAgents = d.openAgents !== false;
      const go = async () => {
        if (d.thread_id) {
          await jumpToThread(d.workspace, d.thread_id, kind);
        } else if (d.workspace !== focusedWsRef.current) {
          try {
            await switchWorkspace(String(d.workspace), { current: focusedWsRef.current });
          } catch { /* daemon down */ }
        }
        if (openAgents) {
          switchToKindRef.current?.("agents");
          window.setTimeout(() => switchToKindRef.current?.("agents"), 250);
        }
      };
      void go();
    };
    window.addEventListener("sy:jump-workspace-run", onJumpWs);
    return () => window.removeEventListener("sy:jump-workspace-run", onJumpWs);
  }, [jumpToThread]);

  /** Fetch one page of older events and prepend them. */
  const onLoadOlder = useCallback(async () => {
    if (loadingOlder || !hasMoreHistory || oldestEventId === null) return;
    const tid = focusedThreadRef.current;
    if (!tid) return;
    setLoadingOlder(true);
    try {
      const r = await fetch(
        `/api/rail/events?before_id=${oldestEventId}&limit=50` +
        `&thread_id=${encodeURIComponent(tid)}`,
      );
      if (!r.ok) return;
      const body = (await r.json()) as { events: RailEvent[] };
      const older = hydrateEvents(body.events);
      if (older.length === 0) {
        setHasMoreHistory(false);
        return;
      }
      setEntries((prev) => [...older, ...prev]);
      setOldestEventId(body.events[0]!.event_id);
      // If we got fewer than the page size, we've reached the start.
      if (body.events.length < 50) setHasMoreHistory(false);
    } finally {
      setLoadingOlder(false);
    }
  }, [loadingOlder, hasMoreHistory, oldestEventId]);

  /** Hydrate the rail every time the workspace changes. The rail shows
   *  ONE thread: the daemon's focused thread when it has one (hello
   *  carried it into focusedThreadRef), else auto-focus the most
   *  recent thread so reopening the app continues where the user left
   *  off. A workspace with no threads yet gets an empty rail — the
   *  first turn creates one (RUN_STARTED adopts it). */
  useEffect(() => {
    if (!workspace) return;
    if (suppressRailHydrateRef.current) {
      suppressRailHydrateRef.current = false;
      return;
    }
    let cancelled = false;
    const epoch = railEpochRef.current;
    const helloTid = focusedThreadRef.current;
    if (helloTid) hydrateThread(helloTid); // paint fast; kind resolves below
    else {
      setEntries((prev) => prev.filter((e) => e.source === "permission"));
      setOldestEventId(null);
      setHasMoreHistory(false);
    }
    // Always resolve against /api/threads: it supplies the focused
    // thread's KIND (transcript vs xterm surface) and, when the
    // daemon has no focus yet, the most-recent thread to auto-focus
    // so reopening the app continues where the user left off.
    fetch("/api/threads")
      .then((r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return r.json();
      })
      .then((body: {
        threads: { thread_id: string; kind: string }[];
        focused: string | null;
      }) => {
        if (cancelled || epoch !== railEpochRef.current) return;
        const tid = helloTid ?? body.focused ?? body.threads[0]?.thread_id ?? null;
        if (!tid) return; // brand-new workspace — empty rail
        const row = body.threads.find((t) => t.thread_id === tid);
        focusedThreadKindRef.current = row?.kind ?? "structured-agent";
        setFocusedThreadKind(row?.kind ?? "structured-agent");
        // hello can adopt this thread after the effect started with no
        // focus. In that case the opening hydrate was skipped, so load
        // history here even though focusedThreadRef already matches.
        // Do not overwrite a thread the user focused while this fetch
        // was in flight.
        if (!helloTid && !focusedThreadRef.current) {
          focusedThreadRef.current = tid;
          setFocusedThread(tid);
          hydrateThread(tid);
          // Tell the daemon so dispatch continues this thread rather
          // than minting a fresh one. Fire-and-forget; idempotent.
          void fetch("/api/threads/focus", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ thread_id: tid }),
          }).catch(() => { /* reconnect hello resyncs */ });
        } else if (!helloTid && focusedThreadRef.current === tid) {
          hydrateThread(tid);
        }
      })
      .catch((e: Error) => {
        // Don't leave a silently-blank rail — surface it as a notice so
        // the user knows history failed to load (daemon down / fetch
        // error) rather than assuming the workspace has no history.
        if (cancelled) return;
        setHasMoreHistory(false);
        setEntries([{
          id: ++idRef.current,
          source: "notice",
          kind: null,
          text: `Couldn't load thread history: ${e.message}. Live messages will still appear.`,
        }]);
      });
    return () => {
      cancelled = true;
    };
  }, [workspace, hydrateThread]);

  // ── Away-digest (D5): "while you were away" on return ──────────
  // Last-seen is tracked per workspace in localStorage (heartbeat
  // while visible, stamped on hide). Returning after >30 min fetches
  // the deterministic digest and drops it into the rail + a toast.
  useEffect(() => {
    if (!workspace) return;
    const KEY = `sy:last-seen:${workspace}`;
    const mark = () => {
      try { localStorage.setItem(KEY, String(Date.now() / 1000)); } catch { /* quota */ }
    };
    const check = async () => {
      let last = 0;
      try { last = parseFloat(localStorage.getItem(KEY) ?? "0") || 0; } catch { /* ignore */ }
      mark();
      if (!last) return;
      const away = Date.now() / 1000 - last;
      if (away < 30 * 60) return;
      try {
        const r = await fetch(`/api/digest?since=${last}`);
        if (!r.ok) return;
        const d = (await r.json()) as {
          total: number;
          by_kind: Record<string, number>;
          notable: { kind: string; summary: string }[];
          pending_reviews: number;
        };
        if (d.total === 0 && d.pending_reviews === 0) return;
        const hours = Math.round(away / 360) / 10;
        const kinds = Object.entries(d.by_kind)
          .sort((a, b) => b[1] - a[1])
          .slice(0, 5)
          .map(([k, n]) => `${n} ${k}`)
          .join(" · ");
        const lines = [
          `While you were away (~${hours}h): ${d.total} events — ${kinds}.`,
          ...d.notable.map((n) => `  · [${n.kind}] ${n.summary}`),
          ...(d.pending_reviews
            ? [`  · ${d.pending_reviews} charter amendment(s) awaiting review`]
            : []),
        ];
        setEntries((prev) => [...prev, {
          id: ++idRef.current,
          source: "notice",
          kind: null,
          text: lines.join("\n"),
        }]);
        pushToast({
          text: `while you were away: ${d.total} events — digest in the rail`,
        }, 15000);
      } catch { /* daemon down / older daemon */ }
    };
    void check();
    const onVis = () => {
      if (document.visibilityState === "visible") void check();
      else mark();
    };
    document.addEventListener("visibilitychange", onVis);
    const iv = window.setInterval(mark, 60_000);
    return () => {
      document.removeEventListener("visibilitychange", onVis);
      window.clearInterval(iv);
    };
  }, [workspace, pushToast]);

  const switchToKind = useCallback(
    (kindIn: string) => {
      // No CE → no Graph tab: page routes that would open the graph's
      // doc modal open the page in the Editor instead.
      const kind = kindIn === "graph" && graphHiddenRef.current ? "markdown" : kindIn;
      // Zen: the graph is always visible (left pane); every other
      // kind lands on the right-pane surface host. Reaching a kind
      // clears a pending artifact of that kind — the user got there.
      if (uiModeRef.current === "zen") {
        if (kind === "graph") return true;
        const t = mode.tabs.find((x) => x.kind === kind);
        if (!t) return false;
        setZenSurface(t.id);
        setZenArtifact((cur) => (cur && cur.kind === kind ? null : cur));
        return true;
      }
      const t = mode.tabs.find((x) => x.kind === kind);
      if (!t) return false;
      if (tabPopout.isPopped(t.id)) {
        tabPopout.focusTab(t.id);
        return true;
      }
      setActiveTab(t.id);
      return true;
    },
    [mode, tabPopout],
  );

  // Stable handle for the WS callback (mounted once) to call the
  // latest switchToKind without re-binding the listener every time
  // mode changes.
  // Publish the active tab for the agent's read-only ui_state tool.
  useEffect(() => {
    const t = visibleTabs.find((x) => x.id === activeTab);
    if (!t) return;
    void fetch("/api/ui/focus", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        surface: "tabs", active_id: t.id, active_kind: t.kind,
        active_title: t.title, mode: uiModeRef.current,
      }),
    }).catch(() => { /* ignore */ });
  }, [activeTab, visibleTabs]);

  const switchToKindRef = useRef(switchToKind);
  useEffect(() => {
    switchToKindRef.current = switchToKind;
  }, [switchToKind]);

  useEffect(() => registerCombo({
    key: "j",
    description: "Agents tab",
    handler: () => { switchToKindRef.current?.("agents"); },
  }), []);

  const tabsValue = useMemo(
    () => ({
      tabs: mode.tabs,
      activeId: activeTab,
      setActive: setActiveTab,
      switchToKind,
      closeTab,
    }),
    [mode, activeTab, switchToKind, closeTab],
  );

  // ⌘K palette: wiki pages join the fuzzy list (D5 + Zen ruling —
  // page find/search is the palette's job). Power opens the graph
  // doc modal; Zen opens the right-pane Editor.
  const palettePages = useMemo(
    () => (graphData?.nodes ?? []).map((n) => ({
      id: n.id,
      title: n.title ?? n.id,
    })),
    [graphData],
  );
  const paletteOpenPage = useCallback((id: string) => {
    const page = graphDataRef.current?.pages[id];
    setSelection({ kind: "page", id, path: page?.path ?? id });
    switchToKindRef.current?.(
      uiModeRef.current === "zen" ? "markdown" : "graph",
    );
  }, [setSelection]);

  // Derived (not an entry, so reconnect/re-hydration can't wipe it):
  // when the active workspace has no built wiki/graph, pin a one-click
  // "set up the wiki + run the curator" action in the rail.
  const noWikiAction =
    !wikiIsOff(mode) && graphError && /no wiki|viewer\.sh|build failed/i.test(graphError)
      ? {
          text: "No wiki is set up in this workspace yet.",
          label: "Set up wiki + run curator",
          // Server-side slash: the daemon runs CE's setup.sh (the rail
          // agent is sandboxed shell-less + setup.sh is interactive),
          // builds the viewer, then dispatches the curator to ingest
          // vault/. See _handle_setup_wiki.
          command: "/setup-wiki",
        }
      : null;

  return (
    <TabsProvider value={tabsValue}>
      <SelectionProvider value={{ selection, setSelection }}>
        {popoutBind ? (
          <PopoutTabWindow
            binding={popoutBind}
            tab={mode.tabs.find((t) => t.id === popoutBind.tabId) ?? null}
            workspace={workspace}
            workspaceMismatch={popoutMismatch}
            modeWorkspace={modeWorkspace}
            graphData={graphData}
            graphError={graphError}
            termWs={termWsApi}
            onReturn={() => {
              /* pagehide posts closed; the main window confirms before docking */
            }}
          />
        ) : uiMode === "zen" ? (
          <ZenShell
            workspace={workspace}
            workspaces={workspacesState}
            product={product}
            onProduct={applyProduct}
            graphVisible={product.graph !== false && product.defaults?.graph !== false}
            workspaceHydrating={workspaceHydrating}
            graphData={graphData}
            graphError={graphError}
            filesVersion={filesVersion}
            tabs={zenTabs}
            surface={zenSurface}
            setSurface={setZenSurfaceChecked}
            artifact={zenArtifact}
            onJumpArtifact={jumpToArtifact}
            entries={entries}
            onSubmit={onSubmit}
            focusedThread={focusedThread}
            focusedThreadKind={focusedThreadKind}
            onSwitchThread={onSwitchThread}
            onNewThread={onNewThread}
            termWs={termWsApi}
            activeRunIds={activeRunIds}
            activeRuns={activeRuns}
            hasMoreHistory={hasMoreHistory}
            loadingOlder={loadingOlder}
            onLoadOlder={onLoadOlder}
            onOpenSettings={() => setSettingsOpen(true)}
            onOpenHelp={() => { setHelpTopic(null); setHelpOpen(true); }}
            onReset={onReset}
            otherPerms={otherPerms}
            pinnedAction={noWikiAction}
            runProgress={runStrip.snap}
            runSteers={runStrip.steers}
            filesOpen={runStrip.filesOpen}
            onToggleProgressFiles={() => setRunStrip((s) => reduceStrip(s, { type: "toggle_files" }))}
            onStopRun={() => requestStop(fetch, focusedThreadRef.current)}
            onSteerRun={async (text: string) => {
              const tid = focusedThreadRef.current;
              const applied = await requestSteer(
                fetch, tid, text, focusedThreadRef.current,
                runStripRef.current.snap?.run_id ?? "",
              );
              if (applied.apply && applied.steer) {
                const steer = applied.steer;
                setRunStrip((prev) => reduceStrip(prev, { type: "steer", steer }));
                setEntries((prev) => prev.some((e) => e.source === "steer" && e.steer_id === steer.id)
                  ? prev
                  : [...prev, {
                    id: ++idRef.current,
                    source: "steer",
                    text: steer.text,
                    steer_id: steer.id,
                    run_id: steer.run_id,
                    status: "queued",
                  }]);
              }
              return applied.result;
            }}
            onFollowUpSteer={(text: string) => {
              window.dispatchEvent(new CustomEvent("sy:rail-set-input", { detail: { text, focus: true } }));
            }}
          />
        ) : (
        <Shell
          topbar={
            <TopBar
              workspaces={workspacesState}
              modeName={mode.name}
              hydrating={workspaceHydrating}
              product={product}
              onProduct={applyProduct}
              onOpenSettings={() => setSettingsOpen(true)}
              onOpenHelp={() => { setHelpTopic(null); setHelpOpen(true); }}
            />
          }
          sidebar={
            // key by workspace so a switch fully remounts the BROWSER
            // (graph sidebar + FileBrowser) — no stale pages/tree from
            // the previous workspace, and a clean empty state when the
            // new workspace has no built wiki.
            <Sidebar
              key={workspace}
              data={graphData}
              error={graphError}
              filesVersion={filesVersion}
              uiModeLocked={Boolean(product.ui_mode_lock || product.defaults?.ui_mode_lock)}
            />
          }
          center={
            // Same: remount the center tabs on workspace switch so the
            // Table re-seeds, the Graph re-fetches, etc. — nothing from
            // the previous workspace lingers.
            <CenterColumn
              key={workspace}
              tabs={visibleTabs}
              activeId={activeTab}
              onSelect={onSelectCenterTab}
              graphData={graphData}
              graphError={graphError}
              onToggleTabScope={onToggleTabScope}
              hasFocusedThread={focusedThread !== null}
              termWs={termWsApi}
              poppedIds={tabPopout.poppedIds}
              blockedNotice={tabPopout.blockedNotice}
              onPopOut={onPopOutTab}
              onReturnTab={tabPopout.returnTab}
              onFocusPopout={tabPopout.focusTab}
              onDismissNotice={tabPopout.dismissNotice}
            />
          }
          rail={
            <Rail
              entries={entries}
              onSubmit={onSubmit}
              onReset={onReset}
              onLoadOlder={onLoadOlder}
              hasMoreHistory={hasMoreHistory}
              loadingOlder={loadingOlder}
              pinnedAction={noWikiAction}
              otherPerms={otherPerms}
              activeRunIds={activeRunIds}
              turnBusy={threadIsBusy(activeRuns, focusedThread)}
              activeRuns={activeRuns}
              workspace={workspace}
              focusedThread={focusedThread}
              focusedThreadKind={focusedThreadKind}
              onSwitchThread={onSwitchThread}
              onNewThread={onNewThread}
              termWs={termWsApi}
              poppedOutTab={poppedTerminalTab}
              onPopOutTerminal={onPopOutTerminal}
              onPopInTerminalTab={onPopInTerminalTab}
              onJumpToTab={setActiveTab}
              runProgress={runStrip.snap}
              runSteers={runStrip.steers}
              filesOpen={runStrip.filesOpen}
              onToggleProgressFiles={() => setRunStrip((s) => reduceStrip(s, { type: "toggle_files" }))}
              onStopRun={() => requestStop(fetch, focusedThreadRef.current)}
              onSteerRun={async (text: string) => {
                const tid = focusedThreadRef.current;
                const applied = await requestSteer(
                  fetch, tid, text, focusedThreadRef.current,
                  runStripRef.current.snap?.run_id ?? "",
                );
                if (applied.apply && applied.steer) {
                  const steer = applied.steer;
                  setRunStrip((prev) => reduceStrip(prev, { type: "steer", steer }));
                  setEntries((prev) => prev.some((e) => e.source === "steer" && e.steer_id === steer.id)
                    ? prev
                    : [...prev, {
                      id: ++idRef.current,
                      source: "steer",
                      text: steer.text,
                      steer_id: steer.id,
                      run_id: steer.run_id,
                      status: "queued",
                    }]);
                }
                return applied.result;
              }}
              onFollowUpSteer={(text: string) => {
                window.dispatchEvent(new CustomEvent("sy:rail-set-input", { detail: { text, focus: true } }));
              }}
            />
          }
        />
        )}
        <SettingsModal
          open={settingsOpen}
          focusSection={settingsFocus}
          onClose={() => { setSettingsOpen(false); setSettingsFocus(null); }}
          onQuit={requestQuit}
          onRestart={requestRestart}
          onUpdate={requestUpdate}
          hiddenGroups={product.settings_hide ?? product.settings?.hide ?? []}
        />
        <HelpModal open={helpOpen} topic={helpTopic} onClose={() => { setHelpOpen(false); setHelpTopic(null); }} />
        <UploadVaultDialog />
        <PublicWriteDialog />
        {!popoutBind && <Walkthrough
          open={walkthroughOpen}
          onClose={() => { setWalkthroughOpen(false); setWalkthroughSettled(true); }}
          ctx={{
            graphData,
            switchToKind: (kind) => switchToKindRef.current?.(kind) ?? false,
            setSelection,
            setSettingsOpen,
            setUiMode: (mode) => {
              try { localStorage.setItem("sy:ui-mode", mode); } catch { /* */ }
              setUiMode(mode);
              window.dispatchEvent(new CustomEvent("sy:ui-mode", { detail: { mode } }));
            },
            uiMode,
            uiModeLock: Boolean(product.ui_mode_lock || product.defaults?.ui_mode_lock),
            graphHidden,
            visibleTabIds: visibleTabs.map((t) => t.id),
          }}
        />}
        {!popoutBind && (
        <FirstRunWizard
          workspace={workspace}
          graphError={graphError}
          ready={walkthroughSettled && !walkthroughOpen}
          onOpenSettings={() => setSettingsOpen(true)}
          onOpenHelp={() => { setHelpTopic(null); setHelpOpen(true); }}
        />
        )}
        {!popoutBind && <CommandPalette
          tabs={uiMode === "zen" ? zenTabs : visibleTabs}
          activeTab={uiMode === "zen" ? zenSurface : activeTab}
          setActiveTab={uiMode === "zen" ? setZenSurfaceChecked : onSelectCenterTab}
          workspaces={workspacesState}
          onSwitchThread={onSwitchThread}
          pages={palettePages}
          onOpenPage={paletteOpenPage}
          extra={uiMode === "zen" && zenArtifact ? [{
            label: `Latest artifact — ${zenArtifact.label}`,
            hint: "open ↗",
            run: jumpToArtifact,
          }] : undefined}
        />}
        {toasts.length > 0 && (
          <div className="sy-toasts">
            {toasts.map((t) => (
              <div key={t.id} className={"sy-toast" + (t.err ? " sy-toast--err" : "")}>
                <span className="sy-toast-text">{t.text}</span>
                {t.jump && (
                  <button
                    type="button"
                    className="sy-toast-jump"
                    onClick={() => {
                      const j = t.jump!;
                      setToasts((cur) => cur.filter((x) => x.id !== t.id));
                      void jumpToThread(j.workspace, j.threadId, j.kind);
                    }}
                  >
                    jump ↗
                  </button>
                )}
                {t.switchTo && (
                  <button
                    type="button"
                    className="sy-toast-jump"
                    onClick={() => {
                      const path = t.switchTo!;
                      setToasts((cur) => cur.filter((x) => x.id !== t.id));
                      void switchWorkspace(path, { current: focusedWsRef.current });
                    }}
                  >
                    open ↗
                  </button>
                )}
                {t.openKind && (
                  <button
                    type="button"
                    className="sy-toast-jump"
                    onClick={() => {
                      setToasts((cur) => cur.filter((x) => x.id !== t.id));
                      if (t.openSelection) setSelection(t.openSelection);
                      switchToKindRef.current?.(t.openKind!);
                    }}
                  >
                    open ↗
                  </button>
                )}
                <button
                  type="button"
                  className="sy-toast-close"
                  onClick={() => setToasts((cur) => cur.filter((x) => x.id !== t.id))}
                  aria-label="Dismiss"
                >
                  ×
                </button>
              </div>
            ))}
          </div>
        )}
        {stopped && <StoppedOverlay />}
      </SelectionProvider>
    </TabsProvider>
  );
}

// ── Rail hydration ────────────────────────────────────────────────

/** Mirrors `conversations.list_events` row shape from the daemon. */
type RailEvent = {
  event_id: number;
  thread_id: string;
  created_at: number;
  kind: string;
  source: string;
  actor: string | null;
  summary: string;
  payload: Record<string, unknown> | null;
  ref_id: string | null;
  run_id: string | null;
};

/** DAG workers persist findings JSON onto the parent thread so the
 *  Agent Space expander can replay them by run_id. The rail thread
 *  view should not render that as chat. */
function railEventHiddenFromChat(r: RailEvent): boolean {
  const p = r.payload;
  if (p && p.hide_from_rail === true) return true;
  if (r.kind !== "assistant") return false;
  const t = (r.summary || "").trimStart().replace(/^```(?:json)?\s*/i, "");
  return t.startsWith('{"findings"')
    || t.startsWith('{ "findings"')
    || t.startsWith('{"classifications"')
    || t.startsWith('{ "classifications"');
}

/** Convert event-log rows into the rail's display shapes. tool_use
 *  rows are paired with their tool_result siblings (matched by ref_id)
 *  so the resulting `tool` entries already carry the result and don't
 *  flash a cursor on hydration. Non-chat event kinds (file_edit_internal,
 *  curation, slash, sql, …) become compact system entries. */
function hydrateEvents(rows: RailEvent[]): RailEntry[] {
  // First pass: map each row to a base RailEntry, skipping tool_result
  // (we'll merge them into matching tool_use entries below).
  const out: RailEntry[] = [];
  const toolByRefId = new Map<string, Extract<RailEntry, { source: "tool" }>>();
  for (const r of rows) {
    if (r.kind === "tool_result") continue;
    if (railEventHiddenFromChat(r)) continue;
    const id = r.event_id;
    if (r.kind === "user") {
      out.push({ id, source: "user", text: r.summary });
    } else if (r.kind === "assistant") {
      out.push({
        id, source: "assistant",
        // Use the persisted run_id so reloaded history groups into run
        // lanes; fall back to a synthetic per-event id (rendered loose)
        // for older rows that predate run_id persistence.
        text: r.summary, run_id: r.run_id ?? `historic-${id}`, done: true,
      });
    } else if (r.kind === "tool_use") {
      const p = (r.payload ?? {}) as Record<string, unknown>;
      const entry: Extract<RailEntry, { source: "tool" }> = {
        id, source: "tool",
        run_id: r.run_id ?? `historic-${id}`,
        tool_id: String(p.id ?? r.ref_id ?? id),
        name: String(p.name ?? r.actor ?? "?"),
        input: (p.input as Record<string, unknown>) ?? {},
      };
      out.push(entry);
      if (r.ref_id) toolByRefId.set(r.ref_id, entry);
    } else if (r.kind === "notice") {
      out.push({ id, source: "notice", text: r.summary, kind: null });
    } else if (r.kind === "reasoning") {
      const p = (r.payload ?? {}) as Record<string, unknown>;
      out.push({
        id, source: "reasoning",
        text: String(p.text ?? r.summary),
        run_id: r.run_id ?? undefined,
      });
    } else if (r.kind === "run_steer") {
      const p = (r.payload ?? {}) as Record<string, unknown>;
      out.push({
        id, source: "steer",
        text: r.summary,
        steer_id: String(p.id ?? r.ref_id ?? id),
        run_id: r.run_id ?? "",
        status: p.status === "queued" ? "queued" : p.status === "not_delivered" ? "not_delivered" : "delivered",
      });
    } else {
      // workspace_switch / file_edit / curation / slash / sql / nav / …
      // — render as a compact system breadcrumb.
      out.push({
        id, source: "system",
        text: `${r.kind === "workspace_switch" ? "·" : `[${r.kind}]`} ${r.summary}`,
      });
    }
  }
  // Second pass: merge tool_result.summary into the matching tool entry.
  for (const r of rows) {
    if (r.kind !== "tool_result") continue;
    if (!r.ref_id) continue;
    const target = toolByRefId.get(r.ref_id);
    if (!target) continue;
    const ok =
      typeof r.payload === "object" && r.payload && "ok" in r.payload
        ? Boolean((r.payload as Record<string, unknown>).ok)
        : true;
    target.result = { ok, summary: r.summary };
  }
  return out;
}

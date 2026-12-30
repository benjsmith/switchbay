import { useCallback, useEffect, useRef, useState } from "react";
import type { TabSpec, Workspaces } from "../ws";
import type { GraphData } from "../lib/graphTypes";
import type { TerminalWsApi } from "../rail/PtyThreadSurface";
import type { ActiveRun } from "../center/activeRun";
import { threadIsBusy } from "../rail/voiceTalk";
import CeGraphSurface from "../widgets/embed/CeGraphSurface";
import ZenSurfaceHost, { type ZenArtifact } from "./ZenSurfaceHost";
import ZenChatBox from "./ZenChatBox";
import Rail, { type RailEntry } from "../rail/Rail";
import ThemeToggle from "../layout/ThemeToggle";
import ModeToggle from "../layout/ModeToggle";
import PasteboardButton from "../layout/PasteboardButton";
import RunningTasksButton from "../layout/RunningTasksButton";
import HelpButton from "../layout/HelpButton";
import SettingsButton from "../layout/SettingsButton";
import WorkspaceSwitcher from "../layout/WorkspaceSwitcher";
import ProductChrome from "../product/ProductChrome";
import type { ProductView } from "../ws";
import useZenTopRowLayout from "./zenTopRowLayout";
import useNarrow from "../layout/useNarrow";
import MobilePaneNav from "../layout/MobilePaneNav";

/**
 * Zen mode (charter, designed 2026-07-05): a minimal alternate shell —
 * three parts only. Left = the graph view, always (Curiosity Engine's
 * viewer, same as Power's Graph tab, no tab header). Right = every other surface, one at a time, behind a
 * dropdown. A draggable central divider resizes them (full-range;
 * double-click resets 50/50). The chat box floats at the bottom over
 * both panes; chrome affordances float too — faint until hovered.
 *
 * Sibling shell in the SAME React tree: App owns all state (WS,
 * entries, threads, tabs); nothing remounts on toggle except the
 * shells' own DOM.
 */

const SPLIT_KEY = "sy:zen-split";

function readSplit(): number {
  try {
    const v = parseFloat(localStorage.getItem(SPLIT_KEY) ?? "");
    if (Number.isFinite(v)) return Math.max(0, Math.min(100, v));
  } catch { /* quota / disabled */ }
  return 50;
}

type Props = {
  workspace: string;
  workspaces: Workspaces;
  product: ProductView;
  onProduct: (next: ProductView) => void;
  graphVisible?: boolean;
  workspaceHydrating?: boolean;
  graphData: GraphData | null;
  graphError: string | null;
  /** Bumped on `files_changed` — reaches the Browser surface's tree. */
  filesVersion: number;
  /** Visible tabs for the right pane (App already excludes graph/
   *  terminal kinds). */
  tabs: TabSpec[];
  surface: string | null;
  setSurface: (s: string) => void;
  artifact: ZenArtifact | null;
  onJumpArtifact: () => void;
  entries: RailEntry[];
  onSubmit: (text: string, opts: {
    n: number; preference?: number; threadId?: string | null; workspace?: string | null;
  }) => boolean | void;
  focusedThread: string | null;
  focusedThreadKind: string | null;
  onSwitchThread: (threadId: string, kind: string) => void;
  onNewThread: (kind?: "structured-agent" | "interactive-pty") => void;
  termWs: TerminalWsApi | null;
  activeRunIds: Set<string>;
  activeRuns: ActiveRun[];
  hasMoreHistory: boolean;
  loadingOlder: boolean;
  onLoadOlder: () => void;
  onOpenSettings: () => void;
  onOpenHelp: () => void;
  onReset: () => void;
  otherPerms?: Extract<RailEntry, { source: "permission" }>[];
  pinnedAction?: { text: string; label: string; command: string } | null;
  runProgress?: import("../rail/runProgress").RunProgressSnap | null;
  runSteers?: import("../rail/runProgress").SteerMsg[];
  filesOpen?: boolean;
  onToggleProgressFiles?: () => void;
  onStopRun?: () => Promise<{ ok: true } | { ok: false; error: string }> | void;
  onSteerRun?: (text: string) => Promise<{ ok: true } | { ok: false; error: string }> | void;
  onFollowUpSteer?: (text: string) => void;
};

export default function ZenShell({
  workspace, workspaces, product, onProduct, graphVisible = true,
  workspaceHydrating = false, graphData, graphError, filesVersion,
  tabs, surface, setSurface, artifact, onJumpArtifact,
  entries, onSubmit, focusedThread, focusedThreadKind,
  onSwitchThread, onNewThread, termWs, activeRunIds, activeRuns,
  hasMoreHistory, loadingOlder, onLoadOlder,
  onOpenSettings, onOpenHelp,
  onReset, otherPerms, pinnedAction,
  runProgress = null, runSteers = [], filesOpen = false,
  onToggleProgressFiles, onStopRun, onSteerRun, onFollowUpSteer,
}: Props) {
  // ── Divider ────────────────────────────────────────────────────
  const [split, setSplit] = useState(readSplit);
  const rootRef = useRef<HTMLDivElement>(null);
  useZenTopRowLayout(rootRef);
  const narrow = useNarrow();
  const [mobilePane, setMobilePane] = useState<"graph" | "surface">("graph");
  useEffect(() => {
    if (!narrow) setMobilePane("graph");
  }, [narrow]);
  useEffect(() => {
    if (!narrow) return;
    const id = window.requestAnimationFrame(() => {
      window.dispatchEvent(new Event("resize"));
    });
    return () => window.cancelAnimationFrame(id);
  }, [narrow, mobilePane]);
  const draggingRef = useRef(false);
  // Mode entry (and a rebuild that remounts the graph) can leave the
  // CE canvas at the previous pane width. Nudge a resize once the
  // 50/50 split has laid out.
  useEffect(() => {
    const id = window.requestAnimationFrame(() => {
      window.dispatchEvent(new Event("resize"));
    });
    return () => window.cancelAnimationFrame(id);
  }, []);
  useEffect(() => {
    try { localStorage.setItem(SPLIT_KEY, String(split)); } catch { /* quota */ }
  }, [split]);

  const onDividerDown = useCallback((ev: React.PointerEvent<HTMLDivElement>) => {
    ev.preventDefault();
    draggingRef.current = true;
    (ev.target as HTMLElement).setPointerCapture(ev.pointerId);
  }, []);
  const onDividerMove = useCallback((ev: React.PointerEvent<HTMLDivElement>) => {
    if (!draggingRef.current) return;
    const root = rootRef.current;
    if (!root) return;
    const rect = root.getBoundingClientRect();
    if (rect.width <= 0) return;
    // Full-range: 0..100 — either pane can vanish; the handle itself
    // stays a fixed-width flex item, so it's always grabbable at the
    // extremes to bring the hidden pane back.
    const pct = ((ev.clientX - rect.left) / rect.width) * 100;
    setSplit(Math.max(0, Math.min(100, pct)));
  }, []);
  const onDividerUp = useCallback((ev: React.PointerEvent<HTMLDivElement>) => {
    draggingRef.current = false;
    try {
      (ev.target as HTMLElement).releasePointerCapture(ev.pointerId);
    } catch { /* not captured */ }
    // The CE graph canvas sizes itself on window resize only — nudge
    // it once the divider settles so the layout fills the new width.
    window.dispatchEvent(new Event("resize"));
  }, []);

  // ── PTY promotion (stage 4) ────────────────────────────────────
  // While promoted, the right pane hosts the focused pty thread's
  // terminal at full height and the chat box pills / shows chat.
  // Never render two xterms against one session: the chat box's pty
  // branch is skipped whenever promotion is on.
  const [ptyPromoted, setPtyPromoted] = useState(false);
  useEffect(() => {
    // Leaving the pty thread (switch/archive) drops the promotion.
    if (focusedThreadKind !== "interactive-pty") setPtyPromoted(false);
  }, [focusedThreadKind, focusedThread]);

  // ⌘J is registered in App and lands on the Agents tab in both modes.

  const chatDocked = surface === "chat";
  const prevSurfaceRef = useRef<string | null>(null);
  useEffect(() => {
    if (surface !== "chat") prevSurfaceRef.current = surface;
  }, [surface]);
  const dockChat = useCallback(() => setSurface("chat"), [setSurface]);
  const floatChat = useCallback(() => {
    const prev = prevSurfaceRef.current;
    setSurface(prev && prev !== "chat" ? prev : "browser");
  }, [setSurface]);

  const turnBusy = threadIsBusy(activeRuns, focusedThread);

  const dockedRail = (
    <Rail
      entries={entries}
      onSubmit={onSubmit}
      onReset={onReset}
      onLoadOlder={onLoadOlder}
      hasMoreHistory={hasMoreHistory}
      loadingOlder={loadingOlder}
      pinnedAction={pinnedAction ?? null}
      otherPerms={otherPerms}
      activeRunIds={activeRunIds}
      turnBusy={turnBusy}
      activeRuns={activeRuns}
      workspace={workspace}
      focusedThread={focusedThread}
      focusedThreadKind={focusedThreadKind}
      onSwitchThread={onSwitchThread}
      onNewThread={onNewThread}
      termWs={termWs}
      embedded
      onFloat={floatChat}
      runProgress={runProgress}
      runSteers={runSteers}
      filesOpen={filesOpen}
      onToggleProgressFiles={onToggleProgressFiles}
      onStopRun={onStopRun}
      onSteerRun={onSteerRun}
      onFollowUpSteer={onFollowUpSteer}
    />
  );

  const chatBox = (
    <ZenChatBox
      entries={entries}
      onSubmit={onSubmit}
      focusedThread={focusedThread}
      focusedThreadKind={focusedThreadKind}
      onSwitchThread={onSwitchThread}
      onNewThread={onNewThread}
      termWs={termWs}
      activeRunIds={activeRunIds}
      turnBusy={turnBusy}
      activeRuns={activeRuns}
      workspace={workspace}
      artifactPending={artifact !== null}
      artifactLabel={artifact?.label ?? null}
      onJumpArtifact={onJumpArtifact}
      ptyPromoted={ptyPromoted}
      onPromotePty={() => setPtyPromoted(true)}
      hasMoreHistory={hasMoreHistory}
      loadingOlder={loadingOlder}
      onLoadOlder={onLoadOlder}
      docked={chatDocked}
      onDock={dockChat}
      onFloat={floatChat}
      runProgress={runProgress}
      runSteers={runSteers}
      filesOpen={filesOpen}
      onToggleProgressFiles={onToggleProgressFiles}
      onStopRun={onStopRun}
      onSteerRun={onSteerRun}
      onFollowUpSteer={onFollowUpSteer}
    />
  );

  const runningCount = activeRuns.filter(
    (r) =>
      r.provider !== "pty"
      && (!r.status || ["running", "planning", "merging"].includes(r.status)),
  ).length;

  const wsName = workspace.split("/").filter(Boolean).pop() ?? "";

  return (
    <div
      className={
        "sy-zen"
        + (graphVisible ? "" : " sy-zen--no-graph")
        + (narrow && graphVisible ? ` sy-zen--pane-${mobilePane}` : "")
      }
      ref={rootRef}
    >
      {graphVisible && (
      <div className="sy-zen-left" style={{ flexBasis: `${split}%` }}>
        {/* Key by workspace: a switch fully remounts the CE graph so
            nothing from the previous workspace lingers (same contract
            as Power's CenterColumn). */}
        <CeGraphSurface
          key={workspace}
          suppressDocModal
          showAddFile
        />
      </div>
      )}
      {graphVisible && (
      <div
        className="sy-zen-divider"
        role="separator"
        aria-orientation="vertical"
        title="Drag to resize · double-click for 50/50"
        onPointerDown={onDividerDown}
        onPointerMove={onDividerMove}
        onPointerUp={onDividerUp}
        onDoubleClick={() => {
          setSplit(50);
          window.setTimeout(() => window.dispatchEvent(new Event("resize")), 0);
        }}
      >
        <span className="sy-zen-divider-grip" />
      </div>
      )}
      <div className="sy-zen-right">
        <ZenSurfaceHost
          tabs={tabs}
          syntheticAllow={product.zen_surfaces}
          surface={surface}
          setSurface={setSurface}
          artifact={artifact}
          onJumpArtifact={onJumpArtifact}
          graphData={graphData}
          graphError={graphError}
          filesVersion={filesVersion}
          workspace={workspace}
          termWs={termWs}
          runningCount={runningCount}
          promotedPty={
            ptyPromoted && focusedThreadKind === "interactive-pty"
              ? focusedThread
              : null
          }
          onReturnPty={() => setPtyPromoted(false)}
          chatSurface={chatDocked ? dockedRail : null}
        />
      </div>

      {/* Floating chrome: same affordances as Power's bar/footer, in
          the same screen regions, but sitting directly over the panes
          — faint until hovered (CSS). */}
      {/* Brand doubles as the workspace switcher — same dropdown as
          Power's top-bar pill (switch / add / share / merge / archive),
          just wearing the faint floating-chrome look. */}
      <div className="sy-zen-left-cluster">
        <ProductChrome product={product} variant="zen" onChanged={onProduct} />
        <WorkspaceSwitcher
          variant="zen"
          workspaces={workspaces}
          modeName="zen"
          fallbackLabel={wsName}
          hydrating={workspaceHydrating}
        />
      </div>
      <div className="sy-zen-chrome sy-zen-chrome--top">
        {narrow ? (
          <ZenMoreMenu onOpenHelp={onOpenHelp} />
        ) : (
          <>
            <RunningTasksButton />
            <PasteboardButton />
            <HelpButton onClick={onOpenHelp} />
          </>
        )}
        <SettingsButton onClick={onOpenSettings} />
      </div>
      <div className="sy-zen-chrome sy-zen-chrome--bottom">
        <ThemeToggle />
        <ModeToggle locked={Boolean(product.ui_mode_lock || product.defaults?.ui_mode_lock)} />
      </div>

      {!chatDocked && chatBox}
      {narrow && graphVisible && (
        <MobilePaneNav
          label="Zen panes"
          active={mobilePane}
          onSelect={(id) => setMobilePane(id === "surface" ? "surface" : "graph")}
          items={[
            { id: "graph", label: "Graph" },
            { id: "surface", label: "Surface" },
          ]}
        />
      )}
    </div>
  );
}

function ZenMoreMenu({ onOpenHelp }: { onOpenHelp: () => void }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onDoc = (ev: MouseEvent) => {
      if (!ref.current?.contains(ev.target as Node)) setOpen(false);
    };
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDoc);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);
  return (
    <div className="sy-topbar-more" ref={ref}>
      <button
        type="button"
        className="sy-icon-btn sy-topbar-more-btn"
        aria-label="More"
        title="More"
        aria-expanded={open}
        aria-haspopup="menu"
        onClick={() => setOpen((v) => !v)}
      >
        <svg viewBox="0 0 16 16" width="16" height="16" fill="currentColor" aria-hidden="true">
          <circle cx="3.5" cy="8" r="1.4" />
          <circle cx="8" cy="8" r="1.4" />
          <circle cx="12.5" cy="8" r="1.4" />
        </svg>
      </button>
      {open && (
        <div className="sy-topbar-more-menu" role="menu" aria-label="More actions">
          <RunningTasksButton />
          <PasteboardButton />
          <HelpButton onClick={() => { setOpen(false); onOpenHelp(); }} />
        </div>
      )}
    </div>
  );
}

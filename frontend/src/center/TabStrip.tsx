import { Suspense, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import type { TabSpec } from "../ws";
import type { GraphData } from "../lib/graphTypes";
import type { TerminalWsApi } from "../rail/PtyThreadSurface";
import PlaceholderTab from "./PlaceholderTab";
import TabErrorBoundary from "./TabErrorBoundary";
import { isBareKind, lookupTabKind, onRegistryChange } from "./tabRegistry";
import CustomTab from "./CustomTab";
import { isCustomTab } from "./customTabTarget";
import { nextTabStripScrollLeft } from "./tabStripScroll";

type Props = {
  tabs: TabSpec[];
  activeId: string | null;
  onSelect: (id: string) => void;
  graphData: GraphData | null;
  graphError: string | null;
  /** Tab scoping (user tabs only): flip workspace-wide ↔ scoped to
   *  the focused thread. Scoped tabs carry a ◈ marker. */
  onToggleScope?: (tab: TabSpec) => void;
  hasFocusedThread?: boolean;
  /** term.* WS adapter for terminal-kind tabs (popped-out PTYs). */
  termWs?: TerminalWsApi | null;
  /** Centre-tab window pop-out (separate browser window). */
  poppedIds?: string[];
  blockedNotice?: string | null;
  onPopOut?: (tabId: string) => void;
  onReturnTab?: (tabId: string) => void;
  onFocusPopout?: (tabId: string) => void;
  onDismissNotice?: () => void;
};

function renderTab(
  tab: TabSpec,
  graphData: GraphData | null,
  graphError: string | null,
  termWs: TerminalWsApi | null,
) {
  if (isCustomTab(tab)) {
    return (
      <CustomTab tab={tab} graphData={graphData} graphError={graphError} termWs={termWs} />
    );
  }
  const entry = lookupTabKind(tab.kind);
  if (entry) {
    const Comp = entry.component;
    return (
      <Comp tab={tab} graphData={graphData} graphError={graphError} termWs={termWs} />
    );
  }
  return <PlaceholderTab tab={tab} comingInStep={undefined} />;
}


// Helper message dropped into the rail when the user clicks the
// trailing "New…" tab affordance. Walks them through the three ways
// to add a new tab kind. Lives here (next to its trigger) rather than
// in some constants module so adding more guidance later is one edit.
const NEW_TAB_TIP = [
  "Want a new kind of tab? Three ways:",
  "",
  "  · Clone an existing one — e.g. \"clone the Plot tab as a Dashboard tab\"",
  "    and I'll copy the widget under a new tab kind for you to tweak.",
  "  · Describe a new one — e.g. \"new tab kind: timeline view of git",
  "    history per file\". I'll scaffold the React component, the daemon",
  "    routes if it needs persistence, and the verb registration.",
  "  · Install an extension pack — \"install pack github:user/bio-pack\"",
  "    pulls a bundle of skills + tab kinds + agent presets at once",
  "    (see the pack loader, step S in plan.md).",
  "",
  "Tab kinds register themselves at startup via the verbs registry —",
  "once the new kind exists, you can pin it in `.workbench/mode.json`.",
].join("\n");

// System tabs belong to the right of the strip, past every other tab.
function isSystemTab(t: TabSpec): boolean {
  return t.source === "system";
}

export default function TabStrip({
  tabs, activeId, onSelect, graphData, graphError,
  onToggleScope, hasFocusedThread, termWs,
  poppedIds, blockedNotice, onPopOut, onReturnTab, onFocusPopout, onDismissNotice,
}: Props) {
  const popped = new Set(poppedIds ?? []);
  const docked = tabs.filter((t) => !popped.has(t.id));
  const activeCandidate = tabs.find((t) => t.id === activeId) ?? docked[0] ?? tabs[0];
  const active = activeCandidate && popped.has(activeCandidate.id)
    ? (docked[0] ?? activeCandidate)
    : activeCandidate;
  const [menu, setMenu] = useState<{ tabId: string; x: number; y: number } | null>(null);
  useEffect(() => {
    if (!menu) return;
    const close = () => setMenu(null);
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") close();
    };
    window.addEventListener("mousedown", close);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", close);
      window.removeEventListener("keydown", onKey);
    };
  }, [menu]);
  // Force a re-render when the registry changes — pack tabs may
  // arrive after first render. The state value itself is unused;
  // we just want React to retick.
  const [, setTick] = useState(0);
  useEffect(() => onRegistryChange(() => setTick((t) => t + 1)), []);

  // Mark the strip while tabs extend past its right edge, so CSS can fade
  // that edge as a hint to scroll.
  const stripRef = useRef<HTMLElement | null>(null);
  useEffect(() => {
    const el = stripRef.current;
    if (!el) return;
    const update = () => {
      const more = el.scrollLeft + el.clientWidth < el.scrollWidth - 1;
      el.dataset.overflowEnd = more ? "true" : "false";
    };
    update();
    el.addEventListener("scroll", update, { passive: true });
    const ro = new ResizeObserver(update);
    ro.observe(el);
    for (const child of Array.from(el.children)) ro.observe(child);
    return () => {
      el.removeEventListener("scroll", update);
      ro.disconnect();
    };
  });

  // Overview is the landing tab; keep the strip pinned to the start so
  // activating it cannot scroll Graph off the left edge. Focus can
  // scroll the overflow strip after paint, so re-pin on the next frames.
  useEffect(() => {
    const el = stripRef.current;
    if (!el) return;
    const pin = () => {
      const next = nextTabStripScrollLeft({
        activeId: active?.id ?? activeId,
        activeKind: active?.kind,
        scrollLeft: el.scrollLeft,
      });
      if (el.scrollLeft !== next) el.scrollLeft = next;
    };
    pin();
    const frame = window.requestAnimationFrame(pin);
    const timer = window.setTimeout(pin, 50);
    return () => {
      window.cancelAnimationFrame(frame);
      window.clearTimeout(timer);
    };
  }, [active?.id, active?.kind, activeId, tabs]);

  // If activeId points at a tab that no longer exists (mode/workspace
  // swap removed it), we render tabs[0] but App still thinks the old id
  // is active — keyboard tab-cycling and any activeTab-keyed logic then
  // disagree with what's on screen. Sync the fallback back to App.
  useEffect(() => {
    if (activeId !== null && !tabs.some((t) => t.id === activeId) && tabs[0]) {
      onSelect(tabs[0].id);
      return;
    }
    if (activeId && popped.has(activeId) && docked[0]) {
      onSelect(docked[0].id);
    }
  }, [activeId, tabs, onSelect, poppedIds]);

  // Partition: ordinary tabs (core/pack/user) keep their array order and
  // source-based dividers; system tabs are hoisted to a trailing group
  // after a separator, just before "+ New…" — regardless of where they
  // sit in mode.json.
  const normalTabs = tabs.filter((t) => !isSystemTab(t));
  const systemTabs = tabs.filter(isSystemTab);

  const renderTabButton = (t: TabSpec, cur: string) => {
    const isPopped = popped.has(t.id);
    return (
    <span className="sy-tab-wrap">
    <button
      role="tab"
      aria-selected={!isPopped && t.id === active?.id}
      data-active={!isPopped && t.id === active?.id}
      data-popped={isPopped ? "true" : "false"}
      data-tab-kind={t.kind}
      data-tour-tab-kind={t.kind}
      className={
        "sy-tab"
        + (t.thread ? " sy-tab--scoped" : "")
        + (isPopped ? " sy-tab--popped" : "")
      }
      onMouseDown={(ev) => {
        // Keep click-focus from scrolling the overflow strip; keyboard
        // focus still lands on the tab.
        if (ev.button === 0) ev.preventDefault();
      }}
      onFocus={() => {
        const el = stripRef.current;
        if (!el) return;
        const next = nextTabStripScrollLeft({
          activeId: t.id,
          activeKind: t.kind,
          scrollLeft: el.scrollLeft,
        });
        if (el.scrollLeft !== next) el.scrollLeft = next;
      }}
      onClick={() => {
        if (isPopped) {
          onFocusPopout?.(t.id);
          return;
        }
        onSelect(t.id);
      }}
      onContextMenu={(ev) => {
        ev.preventDefault();
        const rect = ev.currentTarget.getBoundingClientRect();
        setMenu({ tabId: t.id, x: rect.left, y: rect.bottom + 2 });
      }}
      title={
        isPopped
          ? `${t.title} is open in a separate window — click to focus it`
          : t.pack
            ? `${t.kind} tab · pack ${t.pack}`
            : cur === "system"
              ? `${t.kind} · spans all workspaces`
              : t.thread
                ? `${t.kind} tab · scoped to the focused thread`
                : `${t.kind} tab${cur !== "core" ? ` · ${cur}` : ""}`
      }
    >
      {t.title}
      {isPopped && (
        <span className="sy-tab-popped-mark" aria-hidden="true" title="Open in a separate window">⧉</span>
      )}
      {cur === "user" && onToggleScope && (t.thread || hasFocusedThread) && (
        <span
          className={"sy-tab-scope" + (t.thread ? " sy-tab-scope--on" : "")}
          role="button"
          tabIndex={0}
          aria-label={t.thread
            ? `${t.kind} tab is thread-scoped — activate to make workspace-wide`
            : `Scope the ${t.kind} tab to the focused thread`}
          aria-pressed={!!t.thread}
          title={t.thread
            ? "Thread-scoped — click to make workspace-wide"
            : "Scope this tab to the focused thread"}
          onClick={(ev) => {
            ev.stopPropagation();
            onToggleScope(t);
          }}
          onKeyDown={(ev) => {
            // Nested inside the tab <button>, so it can't itself be a
            // <button>; make it keyboard-operable as a role=button span.
            if (ev.key === "Enter" || ev.key === " ") {
              ev.preventDefault();
              ev.stopPropagation();
              onToggleScope(t);
            }
          }}
        >
          ◈
        </span>
      )}
      {onPopOut && (
        <span
          className="sy-tab-popout"
          role="button"
          tabIndex={0}
          aria-label={isPopped ? `Return the ${t.title} tab to this window` : `Pop out the ${t.title} tab`}
          title={isPopped ? "Return to window" : "Pop out"}
          onClick={(ev) => {
            ev.stopPropagation();
            if (isPopped) onReturnTab?.(t.id);
            else onPopOut(t.id);
          }}
          onKeyDown={(ev) => {
            if (ev.key === "Enter" || ev.key === " ") {
              ev.preventDefault();
              ev.stopPropagation();
              if (isPopped) onReturnTab?.(t.id);
              else onPopOut(t.id);
            }
          }}
        >
          {isPopped ? "↙" : "⧉"}
        </span>
      )}
    </button>
    </span>
    );
  };

  return (
    <>
      <div className="sy-tabstrip-wrap">
      <nav className="sy-tabstrip" role="tablist" ref={stripRef}>
        <span className="sy-tabstrip-label">TABS</span>
        {normalTabs.map((t, i) => {
          const prev = i > 0 ? (normalTabs[i - 1]!.source ?? "core") : null;
          const cur = t.source ?? "core";
          const showDivider = prev !== null && prev !== cur;
          return (
            <span key={t.id} style={{ display: "contents" }}>
              {showDivider && (
                <span
                  className="sy-tab-divider"
                  aria-hidden="true"
                  title={`${cur} tabs`}
                />
              )}
              {renderTabButton(t, cur)}
            </span>
          );
        })}
        {systemTabs.length > 0 && (
          <>
            <span
              className="sy-tab-divider sy-tab-divider--system"
              aria-hidden="true"
              title="cross-workspace"
            />
            {systemTabs.map((t) => (
              <span key={t.id} style={{ display: "contents" }}>
                {renderTabButton(t, "system")}
              </span>
            ))}
          </>
        )}
        <button
          type="button"
          className="sy-tab sy-tab-new"
          data-tour="new-tab"
          onClick={() => {
            window.dispatchEvent(new CustomEvent("sy:rail-system-tip", {
              detail: { text: NEW_TAB_TIP, focus: true },
            }));
          }}
          title="Drop a how-to in the rail and focus the input"
        >
          + New…
        </button>
      </nav>
      <button
        type="button"
        className="sy-tabstrip-more"
        aria-label="More tabs"
        onClick={() => {
          stripRef.current?.scrollBy({ left: 140, behavior: "smooth" });
        }}
      >
        ›
      </button>
      </div>
      {blockedNotice && (
        <div className="sy-tab-popout-notice" role="status">
          <span>{blockedNotice}</span>
          <button type="button" onClick={() => onDismissNotice?.()} aria-label="Dismiss pop-out notice">
            ×
          </button>
        </div>
      )}
      <div
        className={
          "sy-tab-content" + (active && (isBareKind(active.kind) || isCustomTab(active)) ? " sy-tab-content--bare" : "")
        }
        role="tabpanel"
      >
        {active && !popped.has(active.id) ? (
          <TabErrorBoundary key={active.id} label={active.kind}>
            <Suspense fallback={<div className="sy-placeholder"><p>Loading…</p></div>}>
              {renderTab(active, graphData, graphError, termWs ?? null)}
            </Suspense>
          </TabErrorBoundary>
        ) : active && popped.has(active.id) ? (
          <div className="sy-tab-popout-placeholder">
            <p>{active.title} is open in a separate window.</p>
            <button type="button" onClick={() => onFocusPopout?.(active.id)}>Focus window</button>
            <button type="button" onClick={() => onReturnTab?.(active.id)}>Return to window</button>
          </div>
        ) : (
          <PlaceholderTab tab={null} comingInStep={undefined} />
        )}
      </div>
      {menu && createPortal(
        <div
          className="sy-tab-menu"
          role="menu"
          style={{ left: menu.x, top: menu.y }}
          onMouseDown={(ev) => ev.stopPropagation()}
        >
          {popped.has(menu.tabId) ? (
            <>
              <button type="button" role="menuitem" onClick={() => { onFocusPopout?.(menu.tabId); setMenu(null); }}>
                Focus window
              </button>
              <button type="button" role="menuitem" onClick={() => { onReturnTab?.(menu.tabId); setMenu(null); }}>
                Return to window
              </button>
            </>
          ) : (
            <button type="button" role="menuitem" onClick={() => { onPopOut?.(menu.tabId); setMenu(null); }}>
              Pop out
            </button>
          )}
        </div>,
        document.body,
      )}
    </>
  );
}

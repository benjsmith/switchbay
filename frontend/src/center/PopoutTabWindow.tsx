import { Suspense, useEffect, useState } from "react";
import type { TabSpec } from "../ws";
import type { GraphData } from "../lib/graphTypes";
import type { TerminalWsApi } from "../rail/PtyThreadSurface";
import PlaceholderTab from "./PlaceholderTab";
import TabErrorBoundary from "./TabErrorBoundary";
import { isBareKind, lookupTabKind, onRegistryChange } from "./tabRegistry";
import { persistPopoutGeometry, usePopoutWindow } from "./useTabPopout";
import { shouldCloseRemovedPopout, type PopoutBinding } from "./tabPopout";

type Props = {
  binding: PopoutBinding;
  tab: TabSpec | null;
  workspace: string;
  workspaceMismatch: boolean;
  modeWorkspace: string | null;
  graphData: GraphData | null;
  graphError: string | null;
  termWs: TerminalWsApi | null;
  onReturn: () => void;
};

function renderTab(
  tab: TabSpec,
  graphData: GraphData | null,
  graphError: string | null,
  termWs: TerminalWsApi | null,
) {
  const entry = lookupTabKind(tab.kind);
  if (entry) {
    const Comp = entry.component;
    return (
      <Comp tab={tab} graphData={graphData} graphError={graphError} termWs={termWs} />
    );
  }
  return <PlaceholderTab tab={tab} comingInStep={undefined} />;
}

/** Dedicated same-origin window for one centre tab. */
export default function PopoutTabWindow({
  binding, tab, workspace, workspaceMismatch, modeWorkspace, graphData, graphError, termWs, onReturn,
}: Props) {
  usePopoutWindow(binding);
  const [, setTick] = useState(0);
  useEffect(() => onRegistryChange(() => setTick((t) => t + 1)), []);

  useEffect(() => {
    const title = tab?.title || binding.tabId;
    document.title = `${title} · Switch Bay`;
  }, [tab, binding.tabId]);

  const tabRemoved = shouldCloseRemovedPopout({
    modeWorkspace,
    boundWorkspace: binding.workspace,
    tabPresent: Boolean(tab),
    workspaceMismatch,
  });

  useEffect(() => {
    if (!tabRemoved) return;
    persistPopoutGeometry(binding);
    onReturn();
    window.close();
  }, [tabRemoved, binding, onReturn]);

  const returnToMain = () => {
    persistPopoutGeometry(binding);
    onReturn();
    window.close();
  };

  return (
    <div className="sy-popout-shell">
      <header className="sy-popout-bar">
        <div className="sy-popout-bar-title">
          <span className="sy-popout-kicker">Popped out</span>
          <strong>{tab?.title || binding.tabId}</strong>
        </div>
        <button
          type="button"
          className="sy-popout-return"
          onClick={returnToMain}
        >
          Return to window
        </button>
      </header>
      {workspaceMismatch ? (
        <div className="sy-popout-notice" role="status">
          This window is bound to <code>{binding.workspace}</code>, but the
          daemon is currently on <code>{workspace || "another workspace"}</code>.
          Switch back in the main window, or return this tab.
        </div>
      ) : tabRemoved ? (
        <div className="sy-popout-notice" role="status">
          <p>This tab was removed from the workspace.</p>
          <button type="button" className="sy-popout-return" onClick={returnToMain}>
            Close
          </button>
        </div>
      ) : !tab ? (
        <div className="sy-popout-notice" role="status">
          Waiting for the <code>{binding.tabId}</code> tab in this workspace…
        </div>
      ) : (
        <div
          className={
            "sy-tab-content sy-popout-content"
            + (isBareKind(tab.kind) ? " sy-tab-content--bare" : "")
          }
          role="tabpanel"
        >
          <TabErrorBoundary key={tab.id} label={tab.kind}>
            <Suspense fallback={<div className="sy-placeholder"><p>Loading…</p></div>}>
              {renderTab(tab, graphData, graphError, termWs)}
            </Suspense>
          </TabErrorBoundary>
        </div>
      )}
    </div>
  );
}

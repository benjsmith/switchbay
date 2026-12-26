import { useEffect, useRef, useState } from "react";
import {
  currentStateBannerCollapsed,
  currentStateBannerStartsCollapsed,
  fetchPageCurrentState,
  pageChangeCount,
  refreshAfterCheckNow,
  type PageCurrentState,
} from "../../lib/projectKgHealth";

type Props = {
  page: string | null;
  dirty?: boolean;
  workspace?: string | null;
  onReloadPage?: () => Promise<void> | void;
};

export function CheckNowButton({
  page,
  dirty = false,
  workspace = null,
  onReloadPage,
  onRefreshed,
}: {
  page: string | null;
  dirty?: boolean;
  workspace?: string | null;
  onReloadPage?: () => Promise<void> | void;
  onRefreshed?: (state: PageCurrentState | null, reloadPrompt: boolean) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const pageRef = useRef(page);
  const dirtyRef = useRef(dirty);
  const workspaceRef = useRef(workspace);
  const mountedRef = useRef(true);
  pageRef.current = page;
  dirtyRef.current = dirty;
  if (workspace) workspaceRef.current = workspace;

  useEffect(() => {
    mountedRef.current = true;
    void fetch("/api/workspaces").then(async (r) => {
      if (!r.ok) return;
      const body = await r.json() as { active?: unknown };
      if (typeof body.active === "string" && body.active) {
        workspaceRef.current = body.active;
      }
    }).catch(() => { /* workspace compare is best-effort */ });
    return () => { mountedRef.current = false; };
  }, []);

  return (
    <span className="sy-current-state-check">
      <button
        type="button"
        className="sy-editor-btn"
        disabled={busy}
        title="Run the project wiki health pass in the background"
        onClick={async () => {
          if (busy) return;
          const startedPage = pageRef.current;
          const startedWorkspace = workspaceRef.current;
          setBusy(true);
          setNote("");
          try {
            const result = await refreshAfterCheckNow({
              page: startedPage,
              workspace: startedWorkspace,
              getDirty: () => dirtyRef.current,
              getPage: () => pageRef.current,
              getWorkspace: () => workspaceRef.current,
              isActive: () => mountedRef.current,
              reloadPage: onReloadPage,
            });
            if (!mountedRef.current || pageRef.current !== startedPage) return;
            if (result.discarded) return;
            if (!result.ok) {
              setNote(result.error || "Check failed");
              return;
            }
            setNote(result.reloadPrompt ? "Updated — reload to refresh" : "Updated");
            onRefreshed?.(result.pageState, result.reloadPrompt);
          } catch (err) {
            if (!mountedRef.current || pageRef.current !== startedPage) return;
            setNote(err instanceof Error ? err.message : "Check failed");
          } finally {
            if (mountedRef.current) setBusy(false);
          }
        }}
      >
        {busy ? "Checking…" : "Check now"}
      </button>
      {note ? <span className="sy-current-state-note">{note}</span> : null}
    </span>
  );
}

export default function CurrentStateBanner({
  page, dirty = false, workspace = null, onReloadPage,
}: Props) {
  const [state, setState] = useState<PageCurrentState | null>(null);
  const [userExpanded, setUserExpanded] = useState<boolean | undefined>(undefined);
  const [reloadPrompt, setReloadPrompt] = useState(false);
  const pageRef = useRef(page);
  pageRef.current = page;

  useEffect(() => {
    setUserExpanded(undefined);
    setReloadPrompt(false);
    if (!page) {
      setState(null);
      return;
    }
    let cancelled = false;
    void fetchPageCurrentState(page).then((next) => {
      if (!cancelled && pageRef.current === page) setState(next);
    }).catch(() => {
      if (!cancelled && pageRef.current === page) {
        setState((prev) => prev);
      }
    });
    return () => { cancelled = true; };
  }, [page]);

  if (!page || !state || !state.companion) return null;
  const historyCount = pageChangeCount(state);
  const collapsed = userExpanded === undefined
    ? currentStateBannerStartsCollapsed(historyCount)
    : currentStateBannerCollapsed(historyCount, userExpanded);

  return (
    <section className="sy-current-state" aria-label="Current State">
      <div className="sy-current-state-head">
        <button
          type="button"
          className="sy-current-state-toggle"
          aria-expanded={!collapsed}
          onClick={() => setUserExpanded(collapsed)}
        >
          Current State
          {historyCount > 0 ? ` · ${historyCount} ${historyCount === 1 ? "change" : "changes"}` : ""}
        </button>
        <CheckNowButton
          page={page}
          dirty={dirty}
          workspace={workspace}
          onReloadPage={onReloadPage}
          onRefreshed={(next, prompt) => {
            if (pageRef.current !== page) return;
            if (next) setState(next);
            setReloadPrompt(prompt);
          }}
        />
      </div>
      {reloadPrompt && (
        <p className="sy-current-state-reload" role="status">
          This page changed after the health pass.
          <button
            type="button"
            className="sy-editor-btn"
            onClick={() => {
              void Promise.resolve(onReloadPage?.()).then(() => {
                setReloadPrompt(false);
                if (page) {
                  void fetchPageCurrentState(page).then((next) => {
                    if (pageRef.current === page) setState(next);
                  }).catch(() => { /* keep last */ });
                }
              });
            }}
          >
            Reload
          </button>
        </p>
      )}
      {!collapsed && (
        <ul className="sy-current-state-list">
          {state.claims.length === 0 && (
            <li className="sy-current-state-empty">No current claims on this page.</li>
          )}
          {state.claims.map((claim) => (
            <li key={claim.claim}>
              <span>{claim.statement}</span>
              {claim.errata ? (
                <span className="sy-current-state-src"> {claim.errata}</span>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

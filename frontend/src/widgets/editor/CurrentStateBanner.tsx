import { useEffect, useState } from "react";
import {
  currentStateBannerCollapsed,
  currentStateBannerStartsCollapsed,
  fetchPageCurrentState,
  refreshAfterCheckNow,
  type PageCurrentState,
} from "../../lib/projectKgHealth";

type Props = {
  page: string | null;
  dirty?: boolean;
  onReloadPage?: () => Promise<void> | void;
};

export function CheckNowButton({
  page,
  dirty = false,
  onReloadPage,
  onRefreshed,
}: {
  page: string | null;
  dirty?: boolean;
  onReloadPage?: () => Promise<void> | void;
  onRefreshed?: (state: PageCurrentState | null, reloadPrompt: boolean) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  return (
    <span className="sy-current-state-check">
      <button
        type="button"
        className="sy-editor-btn"
        disabled={busy}
        title="Run the project wiki health pass in the background"
        onClick={async () => {
          if (busy) return;
          setBusy(true);
          setNote("");
          try {
            const result = await refreshAfterCheckNow({
              page,
              dirty,
              reloadPage: dirty ? undefined : onReloadPage,
            });
            if (!result.ok) {
              setNote(result.error || "Check failed");
              return;
            }
            setNote(result.reloadPrompt ? "Updated — reload to refresh" : "Updated");
            onRefreshed?.(result.pageState, result.reloadPrompt);
          } catch (err) {
            setNote(err instanceof Error ? err.message : "Check failed");
          } finally {
            setBusy(false);
          }
        }}
      >
        {busy ? "Checking…" : "Check now"}
      </button>
      {note ? <span className="sy-current-state-note">{note}</span> : null}
    </span>
  );
}

export default function CurrentStateBanner({ page, dirty = false, onReloadPage }: Props) {
  const [state, setState] = useState<PageCurrentState | null>(null);
  const [userExpanded, setUserExpanded] = useState<boolean | undefined>(undefined);
  const [reloadPrompt, setReloadPrompt] = useState(false);

  useEffect(() => {
    setUserExpanded(undefined);
    setReloadPrompt(false);
    if (!page) {
      setState(null);
      return;
    }
    let cancelled = false;
    void fetchPageCurrentState(page).then((next) => {
      if (!cancelled) setState(next);
    }).catch(() => {
      if (!cancelled) {
        setState({ companion: false, page, errata_count: 0, collapsed_default: true, claims: [] });
      }
    });
    return () => { cancelled = true; };
  }, [page]);

  if (!page || !state || !state.companion) return null;
  const collapsed = userExpanded === undefined
    ? currentStateBannerStartsCollapsed(state.errata_count)
    : currentStateBannerCollapsed(state.errata_count, userExpanded);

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
          {state.errata_count > 0 ? ` · ${state.errata_count} errata` : ""}
        </button>
        <CheckNowButton
          page={page}
          dirty={dirty}
          onReloadPage={onReloadPage}
          onRefreshed={(next, prompt) => {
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
                  void fetchPageCurrentState(page).then(setState).catch(() => { /* keep last */ });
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

import { useEffect, useState } from "react";
import {
  currentStateBannerCollapsed,
  currentStateBannerStartsCollapsed,
  fetchPageCurrentState,
  postCheckNow,
  type PageCurrentState,
} from "../../lib/projectKgHealth";

type Props = {
  page: string | null;
};

export function CheckNowButton() {
  const [busy, setBusy] = useState(false);
  return (
    <button
      type="button"
      className="sy-editor-btn"
      disabled={busy}
      title="Run the project wiki health pass in the background"
      onClick={async () => {
        if (busy) return;
        setBusy(true);
        try {
          await postCheckNow();
        } finally {
          setBusy(false);
        }
      }}
    >
      {busy ? "Checking…" : "Check now"}
    </button>
  );
}

export default function CurrentStateBanner({ page }: Props) {
  const [state, setState] = useState<PageCurrentState | null>(null);
  const [userExpanded, setUserExpanded] = useState<boolean | undefined>(undefined);

  useEffect(() => {
    setUserExpanded(undefined);
    if (!page) {
      setState(null);
      return;
    }
    let cancelled = false;
    void fetchPageCurrentState(page).then((next) => {
      if (!cancelled) setState(next);
    }).catch(() => {
      if (!cancelled) {
        setState({ page, errata_count: 0, collapsed_default: true, claims: [] });
      }
    });
    return () => { cancelled = true; };
  }, [page]);

  if (!page || !state) return null;
  const collapsed = userExpanded === undefined
    ? currentStateBannerStartsCollapsed(state.errata_count)
    : currentStateBannerCollapsed(state.errata_count, userExpanded);

  return (
    <section className="sy-current-state" aria-label="Current State">
      <button
        type="button"
        className="sy-current-state-toggle"
        aria-expanded={!collapsed}
        onClick={() => setUserExpanded(collapsed)}
      >
        Current State
        {state.errata_count > 0 ? ` · ${state.errata_count} errata` : ""}
      </button>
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

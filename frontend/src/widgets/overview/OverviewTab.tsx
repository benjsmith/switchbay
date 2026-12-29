import { useCallback, useEffect, useRef, useState } from "react";
import { useTabs } from "../../center/TabsContext";
import { wikiToggleBody } from "../../lib/wikiMode";
import {
  editorExternalConfigured,
  overviewWikiLabel,
  PREVIEW_EMPTY_HINT,
} from "../../lib/overview";
import {
  openLivePreviewFromOverview,
  queuePreviewFocus,
  type PreviewServerRow,
} from "../../lib/livePreview";
import { refreshEmbedSettings } from "../embed/useProxiedSkillEmbeds";
import WikiSourcesPanel from "./WikiSourcesPanel";

type ActiveRun = {
  thread_id: string;
  title: string;
  run_id?: string;
  status?: string;
};

type OverviewBody = {
  name: string;
  path: string;
  git_branch: string | null;
  wiki: { enabled: boolean; location: string | null };
  active_runs: ActiveRun[];
  preview_servers: PreviewServerRow[];
  preview_validation_issues?: { field?: string; reason?: string }[];
};

export default function OverviewTab() {
  const { switchToKind } = useTabs();
  const switchToKindRef = useRef(switchToKind);
  switchToKindRef.current = switchToKind;
  const [body, setBody] = useState<OverviewBody | null>(null);
  const [previewHidden, setPreviewHidden] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [wikiBusy, setWikiBusy] = useState(false);
  const [wikiError, setWikiError] = useState<string | null>(null);
  const [previewHint, setPreviewHint] = useState<string | null>(null);
  const [editorBusy, setEditorBusy] = useState(false);
  const [editorError, setEditorError] = useState<string | null>(null);
  const [editorConfigured, setEditorConfigured] = useState<boolean | null>(null);
  const [editorSavedError, setEditorSavedError] = useState<string | null>(null);
  const [stale, setStale] = useState(false);
  const loadedRef = useRef(false);

  useEffect(() => {
    void fetch("/api/product").then((r) => r.ok ? r.json() : null).then((body) => {
      const hide = Array.isArray(body?.tabs?.hide) ? body.tabs.hide : [];
      setPreviewHidden(hide.includes("live-preview"));
    }).catch(() => { /* older daemon */ });
  }, []);

  const reload = useCallback(async () => {
    try {
      const r = await fetch("/api/workspaces/overview");
      const b = await r.json().catch(() => ({}));
      if (!r.ok) {
        const message = String((b as { error?: string }).error || r.status);
        if (loadedRef.current) setStale(true);
        setError(message);
        return;
      }
      setBody(b as OverviewBody);
      setError(null);
      setStale(false);
      loadedRef.current = true;
    } catch (e) {
      if (loadedRef.current) setStale(true);
      setError(String(e));
    }
  }, []);

  const reloadEditor = useCallback(async () => {
    try {
      const r = await fetch("/api/settings");
      if (!r.ok) return;
      const b = await r.json() as { editor?: { external?: unknown; error?: string } };
      setEditorConfigured(editorExternalConfigured(b.editor?.external));
      setEditorSavedError(typeof b.editor?.error === "string" ? b.editor.error : null);
    } catch {
      setEditorConfigured(null);
    }
  }, []);

  useEffect(() => {
    void reload();
    void reloadEditor();
    const timer = window.setInterval(() => {
      if (document.hidden) return;
      void reload();
    }, 4000);
    const onVis = () => {
      if (!document.hidden) void reload();
    };
    document.addEventListener("visibilitychange", onVis);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [reload, reloadEditor]);

  const enableWiki = async () => {
    setWikiBusy(true);
    setWikiError(null);
    try {
      const r = await fetch("/api/workspaces/wiki", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(wikiToggleBody(true)),
      });
      const b = await r.json().catch(() => ({}));
      if (!r.ok) {
        setWikiError(String((b as { error?: string }).error || r.status));
        return;
      }
      if ((b as { viewer_started?: boolean }).viewer_started === false) {
        setWikiError(String(
          (b as { viewer_error?: string }).viewer_error
            || "Wiki enabled, but the viewer failed to start",
        ));
      }
      await refreshEmbedSettings();
      window.dispatchEvent(new CustomEvent("sy:wiki-mode"));
      await reload();
      for (let i = 0; i < 30; i += 1) {
        if (switchToKindRef.current("graph") || switchToKindRef.current("markdown")) break;
        await new Promise((resolve) => window.setTimeout(resolve, 100));
      }
    } catch (e) {
      setWikiError(String(e));
    } finally {
      setWikiBusy(false);
    }
  };

  const startPreview = async () => {
    setPreviewHint(null);
    try {
      await openLivePreviewFromOverview(switchToKindRef.current);
    } catch (e) {
      setPreviewHint(String(e));
    }
  };

  const openPreviewServer = async (serverId: string, start: boolean) => {
    queuePreviewFocus({ serverId });
    switchToKindRef.current("live-preview");
    if (!start) return;
    try {
      await fetch("/api/preview/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ server_id: serverId }),
      });
    } catch {
      /* Live Preview tab shows the resulting state */
    }
  };

  const editorMessage = (raw: string) => {
    if (raw === "external editor is not configured") {
      return "Choose an external editor in Settings → Workspace, then try Open Editor again.";
    }
    return raw;
  };

  const openEditor = async () => {
    setEditorBusy(true);
    setEditorError(null);
    try {
      const r = await fetch("/api/workspaces/open-editor", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      const b = await r.json().catch(() => ({}));
      if (!r.ok) {
        setEditorError(editorMessage(String((b as { error?: string }).error || r.status)));
        return;
      }
    } catch (e) {
      setEditorError(String(e));
    } finally {
      setEditorBusy(false);
    }
  };

  const openThread = async (threadId: string) => {
    try {
      await fetch("/api/threads/focus", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ thread_id: threadId }),
      });
    } catch {
      /* hello / reconnect resyncs the rail */
    }
  };

  const openWiki = () => {
    if (!switchToKindRef.current("graph")) switchToKindRef.current("markdown");
  };

  if (error && !body) {
    return (
      <div className="sy-overview">
        <h2>Overview</h2>
        <p className="sy-overview-error">{error}</p>
      </div>
    );
  }

  if (!body) {
    return (
      <div className="sy-overview">
        <h2>Overview</h2>
        <p>Loading workspace…</p>
      </div>
    );
  }

  const wikiOn = Boolean(body.wiki?.enabled);
  const runs = Array.isArray(body.active_runs) ? body.active_runs : [];
  const previews = Array.isArray(body.preview_servers) ? body.preview_servers : [];
  const previewIssues = Array.isArray(body.preview_validation_issues)
    ? body.preview_validation_issues
    : [];

  return (
    <div className="sy-overview">
      <header className="sy-overview-head">
        <h2>{body.name}</h2>
        <p className="sy-overview-path">{body.path}</p>
        <p className="sy-overview-branch">
          {body.git_branch ? <>Branch <code>{body.git_branch}</code></> : "Not a git repository"}
        </p>
      </header>

      <div className="sy-overview-actions">
        {!wikiOn && (
          <button
            type="button"
            className="sy-confirm-btn sy-confirm-btn--primary"
            disabled={wikiBusy}
            onClick={() => void enableWiki()}
          >
            {wikiBusy ? "Enabling wiki…" : "Enable Wiki"}
          </button>
        )}
        {!previewHidden && (
        <button
          type="button"
          className="sy-confirm-btn"
          onClick={() => void startPreview()}
        >
          Start Preview
        </button>
        )}
        <button
          type="button"
          className="sy-confirm-btn"
          disabled={editorBusy}
          onClick={() => void openEditor()}
        >
          {editorBusy ? "Opening editor…" : "Open Editor"}
        </button>
      </div>
      {stale && <p className="sy-overview-hint">Overview is stale; the last refresh failed.</p>}
      {error && body && <p className="sy-overview-error">{error}</p>}
      {wikiError && <p className="sy-overview-error">{wikiError}</p>}
      {previewHint && (
        <p className="sy-overview-hint">{previewHint}</p>
      )}
      {editorError && <p className="sy-overview-error">{editorError}</p>}
      {editorSavedError && !editorError && (
        <p className="sy-overview-error">{editorSavedError}</p>
      )}
      {editorConfigured === false && !editorError && !editorSavedError && (
        <p className="sy-overview-hint">
          Choose an external editor in Settings → Workspace before Open Editor can launch it.
        </p>
      )}

      {!previewHidden && (
      <section className="sy-overview-section" id="sy-overview-preview">
        <h3>Preview servers</h3>
        {previews.length === 0 ? (
          <p className="sy-overview-empty">{PREVIEW_EMPTY_HINT}</p>
        ) : (
          <ul className="sy-overview-previews">
            {previews.map((row) => (
              <li key={row.id}>
                <span>{row.title || row.id}</span>
                <span className="sy-overview-status">{row.state || "stopped"}</span>
                <button
                  type="button"
                  className="sy-confirm-btn"
                  onClick={() => void openPreviewServer(row.id, row.state !== "running")}
                >
                  {row.state === "running" ? "Open" : "Start"}
                </button>
              </li>
            ))}
          </ul>
        )}
        {previewIssues.length > 0 && (
          <ul className="sy-live-preview-issues">
            {previewIssues.map((issue, i) => (
              <li key={i}>{issue.field}: {issue.reason}</li>
            ))}
          </ul>
        )}
      </section>
      )}

      <section className="sy-overview-section">
        <h3>Active runs</h3>
        {runs.length === 0 ? (
          <p className="sy-overview-empty">No runs are in progress in this workspace.</p>
        ) : (
          <ul className="sy-overview-runs">
            {runs.map((run) => (
              <li key={run.thread_id}>
                <button
                  type="button"
                  className="sy-overview-thread"
                  onClick={() => void openThread(run.thread_id)}
                >
                  {run.title || run.thread_id}
                </button>
                {run.status ? <span className="sy-overview-status">{run.status}</span> : null}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="sy-overview-section">
        <h3>Project wiki</h3>
        <p>{overviewWikiLabel(body.wiki)}</p>
        {wikiOn && (
          <button type="button" className="sy-confirm-btn" onClick={openWiki}>
            Open wiki
          </button>
        )}
      </section>

      <WikiSourcesPanel wikiOn={wikiOn} />
    </div>
  );
}

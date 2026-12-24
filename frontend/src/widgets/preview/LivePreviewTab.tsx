import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  PREVIEW_SANDBOX,
  approvalFollowUpPath,
  candidateToServer,
  commandLine,
  editedServerDeclaration,
  peekPreviewFocus,
  previewBadgeLabel,
  previewBadgeState,
  previewErrorRows,
  previewErrorThreadText,
  pageUsesRemotePreview,
  previewExchangeUrl,
  previewFrameUrl,
  previewPathOf,
  previewDraftAfterReload,
  previewSelectLabel,
  previewSelectRows,
  resolvePreviewSelection,
  showApprovalCard,
  showPreviewIframe,
  type PreviewFrameContext,
  submitPreviewApproval,
  subscribePreviewFocus,
  takePreviewFocus,
  type PreviewApprovalFollowUp,
  type PreviewCapturedError,
  type PreviewDetectCandidate,
  type PreviewFocus,
  type PreviewServerRow,
  type PreviewServersBody,
} from "../../lib/livePreview";
import PreviewApprovalCard from "./PreviewApprovalCard";
import PreviewErrorList from "./PreviewErrorList";


async function readJson(response: Response): Promise<Record<string, unknown>> {
  try {
    return await response.json() as Record<string, unknown>;
  } catch {
    return {};
  }
}

export default function LivePreviewTab({
  serverId: boundServerId,
}: {
  serverId?: string | null;
} = {}) {
  const [body, setBody] = useState<PreviewServersBody | null>(null);
  const [selectedId, setSelectedId] = useState<string | null>(boundServerId ?? null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [showLogs, setShowLogs] = useState(false);
  const [logs, setLogs] = useState("");
  const [reloadKey, setReloadKey] = useState(0);
  const [remoteFrameSrc, setRemoteFrameSrc] = useState<string | null>(null);
  const [draft, setDraft] = useState<PreviewServerRow | null>(null);
  const [blankForm, setBlankForm] = useState(false);
  const [commandText, setCommandText] = useState("");
  const [cwd, setCwd] = useState(".");
  const [bridgeOn, setBridgeOn] = useState(false);
  const [errorCount, setErrorCount] = useState(0);
  const [errors, setErrors] = useState<PreviewCapturedError[]>([]);
  const [latestErrorText, setLatestErrorText] = useState("");
  const [errorsOpen, setErrorsOpen] = useState(false);
  const [pendingApprovalAction, setPendingApprovalAction] = useState<PreviewApprovalFollowUp | null>(null);
  const pendingApprovalRef = useRef<PreviewApprovalFollowUp | null>(null);
  const reapprovalRequested = pendingApprovalAction !== null;
  const markPendingApproval = (next: PreviewApprovalFollowUp | null) => {
    pendingApprovalRef.current = next;
    setPendingApprovalAction(next);
  };

  const reload = useCallback(async () => {
    try {
      const r = await fetch("/api/preview/servers");
      const payload = await readJson(r);
      if (!r.ok) {
        setError(String(payload.error || r.status));
        return;
      }
      const next = payload as PreviewServersBody;
      setBody(next);
      setError(null);
      const servers = Array.isArray(next.servers) ? next.servers : [];
      setSelectedId((current) => {
        if (boundServerId && servers.some((row) => row.id === boundServerId)) {
          return boundServerId;
        }
        if (current && servers.some((row) => row.id === current)) return current;
        const fallback = servers.find((row) => row.default) ?? servers[0];
        return fallback?.id ?? current;
      });
      setDraft((current) => previewDraftAfterReload(
        current,
        servers,
        pendingApprovalRef.current !== null,
      ));
    } catch (e) {
      setError(String(e));
    }
  }, [boundServerId]);

  const applyFocus = useCallback((detail: PreviewFocus | null) => {
    if (!detail) return;
    if (detail.serverId) setSelectedId(detail.serverId);
    if (detail.candidate) {
      const server = candidateToServer(detail.candidate);
      if (server) {
        setDraft({
          ...server,
          state: "not_approved",
          approval_status: "needs_approval",
          declared_by: { kind: "user" },
        });
        setSelectedId(server.id);
        setBlankForm(false);
        setCommandText(commandLine(server.command));
        setCwd(server.cwd);
      }
    }
    if (detail.blank) {
      setBlankForm(true);
      setDraft(null);
    }
    takePreviewFocus();
  }, []);

  useEffect(() => {
    applyFocus(peekPreviewFocus());
    return subscribePreviewFocus(applyFocus);
  }, [applyFocus]);

  const reloadErrors = useCallback(async () => {
    try {
      const r = await fetch("/api/preview/errors");
      const payload = await readJson(r);
      setBridgeOn(payload.enabled === true);
      const rows = previewErrorRows(payload);
      const count = Number(payload.count || rows.length || 0);
      setErrors(rows);
      setErrorCount(Number.isFinite(count) ? count : rows.length);
      setLatestErrorText(previewErrorThreadText(rows[0]));
    } catch {
      setBridgeOn(false);
    }
  }, []);

  useEffect(() => {
    void reload();
    void reloadErrors();
    const timer = window.setInterval(() => {
      if (document.hidden) return;
      void reload();
      void reloadErrors();
    }, 2000);
    return () => window.clearInterval(timer);
  }, [reload, reloadErrors]);

  useEffect(() => {
    void reloadErrors();
  }, [reloadErrors, reloadKey]);

  useEffect(() => {
    if (!errorsOpen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setErrorsOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [errorsOpen]);

  const servers = Array.isArray(body?.servers) ? body!.servers! : [];
  const selectRows = useMemo(() => previewSelectRows(servers, draft), [servers, draft]);
  const selected = useMemo(
    () => resolvePreviewSelection(servers, selectedId, draft, reapprovalRequested),
    [draft, reapprovalRequested, selectedId, servers],
  );

  const post = async (path: string, payload: Record<string, unknown>) => {
    const r = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await readJson(r);
    return { r, data };
  };

  const declareDraft = async (server: Record<string, unknown>) => {
    const { r, data } = await post("/api/preview/declare", { server });
    if (!r.ok) throw new Error(String(data.error || r.status));
    setDraft(null);
    setBlankForm(false);
    await reload();
    return data;
  };

  const runPreviewLifecycle = async (
    action: PreviewApprovalFollowUp,
    serverId?: string | null,
  ) => {
    setBusy(true);
    setError(null);
    try {
      const { r, data } = await post(approvalFollowUpPath(action), {
        server_id: serverId || selected?.id,
      });
      if (r.status === 403 && data.needs_approval) {
        const server = data.server as PreviewServerRow | undefined;
        if (server) setDraft(server);
        markPendingApproval(action);
        await reload();
        return;
      }
      if (!r.ok) {
        setError(String(data.error || r.status));
        return;
      }
      setDraft(null);
      markPendingApproval(null);
      await reload();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const startSelected = async (serverId?: string | null) => {
    await runPreviewLifecycle("start", serverId);
  };

  const reloadServer = async (id: string): Promise<PreviewServerRow | null> => {
    const r = await fetch("/api/preview/servers");
    const payload = await readJson(r) as PreviewServersBody;
    const rows = Array.isArray(payload.servers) ? payload.servers : [];
    setBody(payload);
    return rows.find((row) => row.id === id) ?? null;
  };

  const decide = async (
    decision: "allow_once" | "allow_always" | "deny",
    edits?: { commandText: string; cwd: string },
  ) => {
    if (!selected) return;
    setBusy(true);
    setError(null);
    try {
      let current = selected;
      if (draft && !servers.some((row) => row.id === draft.id)) {
        await declareDraft(editedServerDeclaration(
          draft,
          edits?.commandText ?? commandLine(draft.command),
          edits?.cwd || draft.cwd || ".",
        ));
        current = (await reloadServer(draft.id)) || current;
      }
      const result = await submitPreviewApproval({
        server: current,
        decision,
        commandText: edits?.commandText ?? commandLine(current.command),
        cwd: edits?.cwd ?? (current.cwd || "."),
        post: async (path, payload) => {
          const { r, data } = await post(path, payload);
          return { status: r.status, body: data };
        },
        reloadServer,
      });
      if (result.status === 409) {
        const server = result.body.server as PreviewServerRow | undefined;
        if (server) setDraft(server);
        setError("The preview command changed. Review the updated card.");
        return;
      }
      if (result.status >= 400) {
        setError(String(result.body.error || result.status));
        return;
      }
      setDraft(null);
      if (decision !== "deny") {
        const followUp = pendingApprovalRef.current === "restart" ? "restart" : "start";
        await runPreviewLifecycle(followUp, current.id);
      } else {
        markPendingApproval(null);
        await reload();
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const saveEdits = async (next: { command: string[]; cwd: string }) => {
    if (!selected) return;
    await declareDraft({
      id: selected.id,
      title: selected.title || selected.id,
      cwd: next.cwd,
      command: next.command,
      static_dir: selected.static_dir,
      default: Boolean(selected.default),
    });
  };

  const declareBlank = async () => {
    const command = commandText.trim().split(/\s+/).filter(Boolean);
    if (command.length === 0) {
      setError("Enter a command to preview.");
      return;
    }
    setBusy(true);
    try {
      await declareDraft({
        id: "preview",
        title: "Preview",
        cwd: cwd.trim() || ".",
        command,
        default: true,
      });
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const stopSelected = async () => {
    if (!selected) return;
    setBusy(true);
    try {
      await post("/api/preview/stop", { server_id: selected.id });
      setDraft(null);
      markPendingApproval(null);
      await reload();
    } finally {
      setBusy(false);
    }
  };

  const restartSelected = async () => {
    if (!selected) return;
    await runPreviewLifecycle("restart", selected.id);
  };

  const toggleLogs = async () => {
    const next = !showLogs;
    setShowLogs(next);
    if (!next || !selected) return;
    const r = await fetch(
      `/api/preview/logs?server_id=${encodeURIComponent(selected.id)}&lines=200`,
    );
    const data = await readJson(r);
    setLogs(String(data.log || selected.log_tail || ""));
  };

  const frameContext: PreviewFrameContext = {
    pageUrl: window.location.href,
    remoteUiOrigin: body?.remote_ui_origin,
    remoteFallback: body?.remote_default_url,
  };

  const remotePreview = pageUsesRemotePreview(
    frameContext.pageUrl,
    frameContext.remoteUiOrigin,
  );

  useEffect(() => {
    const url = previewFrameUrl(selected, body?.default_url, frameContext);
    const origin = body?.remote_preview_origin;
    if (!remotePreview || !url || !origin || !showPreviewIframe(selected, frameContext)) {
      setRemoteFrameSrc(null);
      return;
    }
    let cancelled = false;
    void (async () => {
      try {
        const response = await fetch("/api/preview/origin-token", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ origin, path: previewPathOf(url) }),
        });
        const payload = await readJson(response);
        if (cancelled) return;
        if (!response.ok || typeof payload.token !== "string") {
          setError(String(payload.error || response.status));
          setRemoteFrameSrc(null);
          return;
        }
        setRemoteFrameSrc(previewExchangeUrl(origin, payload.token));
      } catch (e) {
        if (!cancelled) {
          setError(String(e));
          setRemoteFrameSrc(null);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [
    remotePreview,
    selected,
    body?.default_url,
    body?.remote_preview_origin,
    frameContext.pageUrl,
    frameContext.remoteUiOrigin,
    frameContext.remoteFallback,
    reloadKey,
  ]);

  const popOut = () => {
    const url = remotePreview
      ? remoteFrameSrc
      : previewFrameUrl(selected, body?.default_url, frameContext);
    if (url) window.open(url, "switchbay-preview", "noopener");
  };

  const toggleBridge = async () => {
    setBusy(true);
    try {
      const { r, data } = await post("/api/preview/errors/toggle", { enabled: !bridgeOn });
      if (!r.ok) setError(String(data.error || r.status));
      else setBridgeOn(data.enabled === true);
      await reloadErrors();
    } finally {
      setBusy(false);
    }
  };

  const sendErrorToThread = (captured?: PreviewCapturedError) => {
    const text = captured ? previewErrorThreadText(captured) : latestErrorText;
    if (!text) return;
    window.dispatchEvent(new CustomEvent("sy:send-user-input", {
      detail: { text },
    }));
  };

  const clearErrors = async () => {
    setBusy(true);
    try {
      const r = await fetch("/api/preview/errors", { method: "DELETE" });
      const data = await readJson(r);
      if (!r.ok) {
        setError(String(data.error || r.status));
        return;
      }
      setErrors([]);
      setErrorCount(0);
      setLatestErrorText("");
      await reloadErrors();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const share = async () => {
    setBusy(true);
    try {
      const { r, data } = await post("/api/preview/share", {});
      if (!r.ok) setError(String(data.error || r.status));
    } finally {
      setBusy(false);
    }
  };

  const detect = async () => {
    setBusy(true);
    try {
      const { r, data } = await post("/api/preview/detect", {});
      if (!r.ok) {
        setError(String(data.error || r.status));
        return;
      }
      const candidate = (data && typeof data === "object" && "id" in data
        ? data
        : null) as PreviewDetectCandidate | null;
      const server = candidateToServer(candidate);
      if (server) {
        setDraft({
          ...server,
          state: "not_approved",
          approval_status: "needs_approval",
          declared_by: { kind: "user" },
        });
        setSelectedId(server.id);
        setBlankForm(false);
      } else {
        setBlankForm(true);
      }
    } finally {
      setBusy(false);
    }
  };

  const badge = previewBadgeState(selected);
  const iframeUrl = remotePreview
    ? remoteFrameSrc
    : previewFrameUrl(selected, body?.default_url, frameContext);
  const issues = Array.isArray(body?.validation_issues) ? body!.validation_issues! : [];
  const needsApproval = showApprovalCard(selected, draft, reapprovalRequested);
  const selectValue = selected?.id || "";

  return (
    <div className="sy-live-preview">
      <div className="sy-live-preview-bar">
        <select
          className="sy-live-preview-select"
          aria-label="Preview server"
          value={selectValue}
          onChange={(e) => {
            setSelectedId(e.target.value);
            setDraft(null);
            markPendingApproval(null);
          }}
        >
          {selectRows.length === 0 && <option value="">No servers</option>}
          {selectRows.map((row) => (
            <option key={row.id} value={row.id}>
              {previewSelectLabel(row)}
            </option>
          ))}
        </select>
        <span className={`sy-live-preview-badge sy-live-preview-badge--${badge}`}>
          {previewBadgeLabel(selected)}
        </span>
        <button
          type="button"
          className="sy-confirm-btn"
          disabled={busy}
          onClick={() => setReloadKey((n) => n + 1)}
        >
          Reload
        </button>
        <button
          type="button"
          className="sy-confirm-btn"
          disabled={busy || !selected}
          onClick={() => void restartSelected()}
        >
          Restart
        </button>
        <button
          type="button"
          className="sy-confirm-btn"
          disabled={busy || !selected}
          onClick={() => void stopSelected()}
        >
          Stop
        </button>
        <button
          type="button"
          className="sy-confirm-btn"
          disabled={!selected}
          onClick={() => void toggleLogs()}
        >
          Logs
        </button>
        <button
          type="button"
          className="sy-confirm-btn"
          disabled={!iframeUrl}
          onClick={popOut}
        >
          Pop out
        </button>
        <button
          type="button"
          className="sy-confirm-btn"
          disabled={busy}
          onClick={() => void share()}
        >
          Share manifest
        </button>
        {body?.remote_default_url && (
          <button
            type="button"
            className="sy-confirm-btn"
            disabled={busy}
            onClick={() => {
              const url = selected?.remote_url || body.remote_default_url;
              if (!url) return;
              void navigator.clipboard.writeText(url).catch(() => {
                setError("Could not copy the tailnet preview link.");
              });
            }}
          >
            Copy tailnet preview link
          </button>
        )}
        <button
          type="button"
          className={`sy-confirm-btn${bridgeOn ? " sy-confirm-btn--primary" : ""}`}
          aria-pressed={bridgeOn}
          disabled={busy}
          onClick={() => void toggleBridge()}
        >
          Error bridge {bridgeOn ? "on" : "off"}
        </button>
        <div className="sy-live-preview-errors-wrap">
          <span
            className={`sy-live-preview-badge sy-live-preview-error-count${errorCount > 0 ? " sy-live-preview-error-count--hot" : ""}`}
            aria-label="Preview error count"
          >
            {errorCount}
          </span>
          <button
            type="button"
            className="sy-confirm-btn"
            aria-expanded={errorsOpen}
            aria-label="Toggle preview error list"
            onClick={() => setErrorsOpen((open) => !open)}
          >
            Errors ({errorCount})
          </button>
        </div>
        <button
          type="button"
          className="sy-confirm-btn"
          disabled={!bridgeOn || errorCount < 1}
          onClick={() => sendErrorToThread()}
        >
          Send error to thread
        </button>
      </div>
      {errorsOpen && (
        <PreviewErrorList
          errors={errors}
          busy={busy}
          onSend={(captured) => sendErrorToThread(captured)}
          onClear={() => void clearErrors()}
          onClose={() => setErrorsOpen(false)}
        />
      )}
      {error && <p className="sy-overview-error sy-live-preview-banner">{error}</p>}
      {issues.length > 0 && (
        <ul className="sy-live-preview-issues">
          {issues.map((issue, i) => (
            <li key={i}>{issue.field}: {issue.reason}</li>
          ))}
        </ul>
      )}
      {needsApproval && selected && (
        <PreviewApprovalCard
          key={`${selected.id}:${selected.fingerprint || ""}:${commandLine(selected.command)}:${selected.cwd || "."}`}
          server={selected}
          busy={busy}
          editable
          onDecision={decide}
          onEdit={saveEdits}
        />
      )}
      {blankForm && (
        <div className="sy-preview-approval">
          <h3>Declare a preview command</h3>
          <label className="sy-preview-approval-field">
            Command
            <input
              className="sy-settings-input"
              value={commandText}
              onChange={(e) => setCommandText(e.target.value)}
              placeholder="npm run dev -- --port {port}"
              aria-label="Preview command"
            />
          </label>
          <label className="sy-preview-approval-field">
            Working directory
            <input
              className="sy-settings-input"
              value={cwd}
              onChange={(e) => setCwd(e.target.value)}
              aria-label="Preview cwd"
            />
          </label>
          <div className="sy-preview-approval-actions">
            <button
              type="button"
              className="sy-confirm-btn sy-confirm-btn--primary"
              disabled={busy}
              onClick={() => void declareBlank()}
            >
              Save command
            </button>
          </div>
        </div>
      )}
      {showPreviewIframe(selected, frameContext) && iframeUrl ? (
        <iframe
          key={`${iframeUrl}:${reloadKey}`}
          className="sy-live-preview-frame"
          title={selected?.title || "Live Preview"}
          src={iframeUrl}
          sandbox={PREVIEW_SANDBOX}
        />
      ) : (
        !needsApproval && !blankForm && (
          <div className="sy-live-preview-placeholder">
            <p>
              {selected
                ? `Preview server ${selected.title || selected.id} is ${previewBadgeLabel(selected)}.`
                : "No preview server is declared yet."}
            </p>
            {selected?.error && <p className="sy-overview-error">{selected.error}</p>}
            <div className="sy-overview-actions">
              {selected && selected.approval_status === "denied" ? (
                <button
                  type="button"
                  className="sy-confirm-btn sy-confirm-btn--primary"
                  disabled={busy}
                  onClick={() => setDraft(selected)}
                >
                  Approve
                </button>
              ) : selected ? (
                <button
                  type="button"
                  className="sy-confirm-btn sy-confirm-btn--primary"
                  disabled={busy}
                  onClick={() => void startSelected()}
                >
                  Start
                </button>
              ) : (
                <button
                  type="button"
                  className="sy-confirm-btn sy-confirm-btn--primary"
                  disabled={busy}
                  onClick={() => void detect()}
                >
                  Start
                </button>
              )}
            </div>
          </div>
        )
      )}
      {showLogs && (
        <pre className="sy-live-preview-logs">{logs || selected?.log_tail || "No logs yet."}</pre>
      )}
    </div>
  );
}

import { useCallback, useEffect, useState } from "react";
import { historySelectionRevive, type HistoryEntry } from "../../lib/threadHistory";

/**
 * Transient History tab opened by `/thread-history list`.
 * Clicking a row revives that archived thread and closes the tab.
 */
export default function HistoryTab() {
  const [rows, setRows] = useState<HistoryEntry[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const response = await fetch("/api/threads/history");
      if (!response.ok) {
        setError("Could not load archived threads.");
        return;
      }
      const body = (await response.json()) as { threads?: HistoryEntry[] };
      setRows(body.threads ?? []);
      setError("");
    } catch {
      setError("Could not load archived threads.");
    }
  }, []);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    const refresh = () => { void load(); };
    window.addEventListener("sy:history-refresh", refresh);
    window.addEventListener("sy:threads-changed", refresh);
    return () => {
      window.removeEventListener("sy:history-refresh", refresh);
      window.removeEventListener("sy:threads-changed", refresh);
    };
  }, [load]);

  const close = async () => {
    try {
      await fetch("/api/threads/history/close", { method: "POST" });
    } catch { /* daemon down */ }
  };

  const revive = async (entry: HistoryEntry) => {
    const payload = historySelectionRevive(entry);
    setBusy(entry.thread_id);
    try {
      const response = await fetch("/api/threads/history/revive", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!response.ok) {
        const body = (await response.json().catch(() => ({}))) as { error?: string };
        setError(body.error || "Could not revive that thread.");
        setBusy(null);
        return;
      }
      window.dispatchEvent(new CustomEvent("sy:threads-changed"));
    } catch {
      setError("Could not revive that thread.");
      setBusy(null);
    }
  };

  return (
    <div className="sy-history-tab">
      <div className="sy-history-bar">
        <span className="sy-history-title">History</span>
        <button
          className="sy-report-pop"
          type="button"
          onClick={() => void close()}
          title="Close the History tab — reopen with /thread-history list"
        >
          ✕ close
        </button>
      </div>
      {error && <p className="sy-history-error">{error}</p>}
      {rows.length === 0 && !error && (
        <p className="sy-history-empty">No archived threads.</p>
      )}
      <ol className="sy-history-list">
        {rows.map((row) => (
          <li key={row.thread_id}>
            <button
              type="button"
              className="sy-history-row"
              disabled={busy === row.thread_id}
              onClick={() => void revive(row)}
            >
              <span className="sy-history-index">{row.index}</span>
              <span className="sy-history-id">{row.short_id}</span>
              <span className="sy-history-name">{row.title}</span>
              <span className="sy-history-desc">{row.description}</span>
            </button>
          </li>
        ))}
      </ol>
    </div>
  );
}

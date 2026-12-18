import { useEffect, useState } from "react";
import { lockedUrl, statusReason, type SyncStatus } from "../lib/threadShare";

export default function ThreadSyncSettings({ open }: { open: boolean }) {
  const [status, setStatus] = useState<SyncStatus | null>(null);
  const [url, setUrl] = useState("");
  const [backend, setBackend] = useState("e2ee");
  const [message, setMessage] = useState("");

  useEffect(() => {
    if (!open) return;
    void fetch("/api/thread-sync/status")
      .then((response) => (response.ok ? response.json() : null))
      .then((body: SyncStatus | null) => {
        if (!body) return;
        setStatus(body);
        setUrl(body.server_url || "");
        setBackend(body.backend || "e2ee");
      })
      .catch(() => { /* daemon down */ });
  }, [open]);

  if (!open) return null;
  const reason = status ? statusReason(status) : "";
  const locked = Boolean(status?.lock);

  const save = async () => {
    if (!status) return;
    const next = lockedUrl(status, url);
    if (next === null) {
      setMessage("Your organisation locks the sync server URL.");
      return;
    }
    setMessage("");
    const response = await fetch("/api/thread-sync/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ server_url: next, backend }),
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      setMessage(String(body.message || "could not save"));
      return;
    }
    setStatus(body as SyncStatus);
    setUrl((body as SyncStatus).server_url || "");
    setMessage("Saved.");
  };

  return (
    <section className="sy-settings-section">
      <h3 className="sy-settings-h">Thread sharing</h3>
      <p className="sy-settings-blurb">
        Shared threads sync through a server you run, or through an
        enterprise backend. Message text and files are encrypted on
        this machine before they are uploaded. Tool calls stay here
        unless you share a trace.
      </p>
      {reason && <p className="sy-share-note">{reason}</p>}
      <label className="sy-share-label">
        Backend
        <select
          value={backend}
          disabled={locked}
          onChange={(event) => setBackend(event.target.value)}
        >
          {(status?.backends ?? ["e2ee", "teams", "slack"]).map((name) => (
            <option key={name} value={name}>{name}</option>
          ))}
        </select>
      </label>
      <label className="sy-share-label">
        Sync server URL
        <input
          value={url}
          disabled={locked}
          onChange={(event) => setUrl(event.target.value)}
          placeholder="https://sync.example"
        />
      </label>
      <button type="button" className="sy-share-action" onClick={() => void save()}>
        Save sync settings
      </button>
      {message && <p className="sy-share-note">{message}</p>}
    </section>
  );
}

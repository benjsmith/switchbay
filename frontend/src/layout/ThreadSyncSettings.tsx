import { useEffect, useState } from "react";
import { lockedUrl, statusReason, type SyncStatus } from "../lib/threadShare";
import SettingsMoreInfo from "./SettingsMoreInfo";

function backendLabel(name: string): string {
  if (name === "e2ee") return "End-to-end encrypted";
  if (name === "teams") return "Microsoft Teams";
  if (name === "slack") return "Slack";
  return name;
}

export default function ThreadSyncSettings({ open, onClose }: { open: boolean; onClose: () => void }) {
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
  const backends = status?.backends ?? ["e2ee", "teams", "slack"];
  const backendChoices = backends.includes(backend) ? backends : [backend, ...backends];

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
        Sharing lets collaborators work together on a shared thread.
        Messages and files are encrypted on this machine before they
        leave. To enable it, paste the URL of a sync server on a shared
        network such as Tailscale, or start your own sync server and
        share an invite link with collaborators. Then choose Share on
        the thread bar. On a tailnet, use the sync server URL, for
        example {" "}<code>https://machine.tailnet.ts.net:8443</code>.
        The Switch Bay UI stays on this machine and is not shared.
        When this URL is this machine's tailnet sync address, or a
        loopback address saved here, Switch Bay publishes the local sync
        server on tailnet port 8443. A loopback URL copied from an invite
        does not publish it.
      </p>
      <SettingsMoreInfo section="sharing" onClose={onClose} />
      <p className="sy-settings-help">
        Saved prompts, including this help, live in one JSONL file.{" "}
        <button
          type="button"
          className="sy-settings-more-btn"
          onClick={() => {
            onClose();
            window.dispatchEvent(new CustomEvent("sy:open-prompts-file"));
          }}
        >
          Open saved prompts
        </button>
      </p>
      {reason && <p className="sy-share-note">{reason}</p>}
      <div className="sy-settings-fields">
        <label className="sy-settings-field" htmlFor="sy-thread-sync-backend">
          <span className="sy-settings-field-label">Backend</span>
          <select
            id="sy-thread-sync-backend"
            className="sy-settings-input"
            value={backend}
            disabled={locked}
            onChange={(event) => setBackend(event.target.value)}
          >
            {backendChoices.map((name) => (
              <option key={name} value={name}>{backendLabel(name)}</option>
            ))}
          </select>
        </label>
        <label className="sy-settings-field" htmlFor="sy-thread-sync-url">
          <span className="sy-settings-field-label">Sync server URL</span>
          <input
            id="sy-thread-sync-url"
            className="sy-settings-input"
            value={url}
            disabled={locked}
            onChange={(event) => setUrl(event.target.value)}
            placeholder="https://machine.tailnet.ts.net:8443"
          />
        </label>
      </div>
      <button type="button" className="sy-confirm-btn" onClick={() => void save()}>
        Save sync settings
      </button>
      {message && <p className="sy-share-note">{message}</p>}
    </section>
  );
}

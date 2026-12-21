import { useState } from "react";
import type { CustomTabTarget, TabSpec } from "../ws";
import {
  fileBindPayload,
  previewBindNote,
  previewBindPayload,
  unboundReason,
  type PreviewServer,
} from "./customTabTarget";
import type { CustomTabTargetStatus } from "../ws";

type Props = {
  tab: TabSpec;
  status: CustomTabTargetStatus | null;
  previewServers: PreviewServer[];
  busy: boolean;
  error: string | null;
  onBind: (target: CustomTabTarget) => Promise<void>;
  onRemove: () => Promise<void>;
  heading?: string;
  reason?: string;
};

export default function UnboundTargetPanel({
  tab, status, previewServers, busy, error, onBind, onRemove,
  heading: headingProp, reason: reasonProp,
}: Props) {
  const [filePath, setFilePath] = useState("");
  const [fileError, setFileError] = useState<string | null>(null);
  const reason = reasonProp ?? unboundReason(tab, status);
  const heading = headingProp
    ?? (status?.state === "broken" ? "Broken target" : "Unbound target");
  const note = previewBindNote(previewServers);

  const bindFile = async () => {
    const payload = fileBindPayload(filePath);
    if (!payload) {
      setFileError("Enter a workspace-relative path that stays inside the workspace.");
      return;
    }
    setFileError(null);
    await onBind(payload);
  };

  return (
    <div className="sy-unbound-panel">
      <h2>{tab.title}</h2>
      <p className="sy-unbound-kicker">{heading}</p>
      <p>{reason}</p>
      <div className="sy-unbound-actions">
        <form
          className="sy-unbound-bind-file"
          onSubmit={(ev) => {
            ev.preventDefault();
            void bindFile();
          }}
        >
          <label>
            Bind to a file
            <input
              type="text"
              value={filePath}
              onChange={(ev) => setFilePath(ev.target.value)}
              placeholder="dist/game.html"
              disabled={busy}
              spellCheck={false}
            />
          </label>
          <button type="submit" disabled={busy}>Bind to a file</button>
        </form>
        {fileError && <p className="sy-unbound-error">{fileError}</p>}
        <div className="sy-unbound-preview">
          <div className="sy-unbound-label">Bind to a preview server</div>
          {note ? (
            <p className="sy-unbound-note">{note}</p>
          ) : (
            <div className="sy-unbound-servers">
              {previewServers.map((server) => (
                <button
                  key={server.id}
                  type="button"
                  disabled={busy}
                  onClick={() => {
                    const payload = previewBindPayload(server.id);
                    if (payload) void onBind(payload);
                  }}
                >
                  {server.title || server.id}
                </button>
              ))}
            </div>
          )}
        </div>
        <button
          type="button"
          className="sy-unbound-remove"
          disabled={busy}
          onClick={() => { void onRemove(); }}
        >
          Remove tab
        </button>
      </div>
      {error && <p className="sy-unbound-error">{error}</p>}
    </div>
  );
}

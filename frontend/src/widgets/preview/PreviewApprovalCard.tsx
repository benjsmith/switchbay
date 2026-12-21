import { useMemo, useState } from "react";
import {
  allowAlwaysEnabled,
  declaredByLabel,
  envKeys,
  type PreviewServerRow,
} from "../../lib/livePreview";

type Props = {
  server: PreviewServerRow;
  busy?: boolean;
  editable?: boolean;
  onDecision: (
    decision: "allow_once" | "allow_always" | "deny",
    edits: { commandText: string; cwd: string },
  ) => Promise<void> | void;
  onEdit?: (next: { command: string[]; cwd: string }) => Promise<void> | void;
};

export default function PreviewApprovalCard({
  server, busy, editable, onDecision, onEdit,
}: Props) {
  const [commandText, setCommandText] = useState((server.command || []).join(" "));
  const staticPreview = !(server.command && server.command.length > 0) && Boolean(server.static_dir);
  const [cwd, setCwd] = useState(server.cwd || ".");
  const scripts = server.resolved_scripts || {};
  const changes = server.approval_changes || [];
  const alwaysOk = allowAlwaysEnabled(server);
  const argv = useMemo(() => {
    const parts = commandText.trim().split(/\s+/).filter(Boolean);
    return parts.length > 0 ? parts : (server.command || []);
  }, [commandText, server.command]);

  const saveEdits = async () => {
    if (!onEdit) return;
    await onEdit({ command: argv, cwd: cwd.trim() || "." });
  };

  return (
    <div className="sy-preview-approval">
      <h3>Approve preview command</h3>
      <p>
        Declared by <strong>{declaredByLabel(server.declared_by)}</strong>
        {server.approval_status === "denied" ? " · previously denied" : ""}
      </p>
      {changes.length > 0 && (
        <div className="sy-preview-changes">
          <p>What changed</p>
          <ul>
            {changes.map((change) => <li key={change}>{change}</li>)}
          </ul>
        </div>
      )}
      <dl className="sy-preview-approval-grid">
        <dt>argv</dt>
        <dd>
          {editable ? (
            <input
              className="sy-settings-input"
              value={commandText}
              onChange={(e) => setCommandText(e.target.value)}
              placeholder={staticPreview ? "(static)" : undefined}
              aria-label="Preview command"
            />
          ) : (
            <code>{(server.command || []).join(" ") || "(static)"}</code>
          )}
        </dd>
        <dt>cwd</dt>
        <dd>
          {editable ? (
            <input
              className="sy-settings-input"
              value={cwd}
              onChange={(e) => setCwd(e.target.value)}
              aria-label="Preview cwd"
            />
          ) : (
            <code>{server.cwd || "."}</code>
          )}
        </dd>
        <dt>env keys</dt>
        <dd>
          {envKeys(server.env).length > 0
            ? envKeys(server.env).join(", ")
            : "none"}
        </dd>
      </dl>
      {Object.keys(scripts).length > 0 && (
        <div className="sy-preview-scripts">
          <p>Resolved scripts</p>
          {Object.entries(scripts).map(([name, text]) => (
            <pre key={name}><strong>{name}</strong>{"\n"}{text}</pre>
          ))}
        </div>
      )}
      {editable && onEdit && (
        <button
          type="button"
          className="sy-confirm-btn"
          disabled={busy}
          onClick={() => void saveEdits()}
        >
          Save command
        </button>
      )}
      <div className="sy-preview-approval-actions">
        <button
          type="button"
          className="sy-confirm-btn sy-confirm-btn--primary"
          disabled={busy}
          onClick={() => void onDecision("allow_once", { commandText, cwd })}
        >
          Allow once
        </button>
        <button
          type="button"
          className="sy-confirm-btn"
          disabled={busy || !alwaysOk}
          title={alwaysOk ? undefined : "Allow always is disabled when the script cannot be resolved"}
          onClick={() => void onDecision("allow_always", { commandText, cwd })}
        >
          Allow always
        </button>
        <button
          type="button"
          className="sy-confirm-btn"
          disabled={busy}
          onClick={() => void onDecision("deny", { commandText, cwd })}
        >
          Deny
        </button>
      </div>
    </div>
  );
}

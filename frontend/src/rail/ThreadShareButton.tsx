import { useCallback, useEffect, useState } from "react";
import { canPost, parseInvite, statusReason } from "../lib/threadShare";
import { useEscToClose } from "../lib/useEscToClose";

type Member = {
  member_id: string;
  role: string;
  kind: string;
  display_name: string;
  status: string;
};

type ShareView = {
  enabled: boolean;
  reason: string;
  lock: boolean;
  backend: string;
  server_url: string;
  shared: boolean;
  member_id?: string;
  thread?: { role: string; key_epoch: number; server_url: string } | null;
  members?: Member[];
};

export default function ThreadShareButton({ threadId }: { threadId: string }) {
  const [open, setOpen] = useState(false);
  const [view, setView] = useState<ShareView | null>(null);
  const [inviteRole, setInviteRole] = useState("editor");
  const [invite, setInvite] = useState("");
  const [joinText, setJoinText] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    const response = await fetch(`/api/threads/${encodeURIComponent(threadId)}/share`);
    if (!response.ok) return;
    setView(await response.json() as ShareView);
  }, [threadId]);

  useEffect(() => {
    if (!open) return;
    void load();
  }, [open, load]);

  const run = async (path: string, body?: unknown) => {
    setBusy(true);
    setError("");
    try {
      const response = await fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) {
        setError(String(payload.message || payload.error || "request failed"));
        return payload;
      }
      await load();
      return payload;
    } finally {
      setBusy(false);
    }
  };

  useEscToClose(() => setOpen(false), open);

  const role = view?.thread?.role ?? "";
  const reason = view ? statusReason(view) : "";

  return (
    <div className="sy-share-wrap">
      <button
        type="button"
        className="sy-thread-new sy-share-btn"
        title="Share this thread"
        onClick={() => setOpen((value) => !value)}
      >
        Share
      </button>
      {open && (
        <div className="sy-share-panel" role="dialog" aria-label="Share thread">
          <p className="sy-share-title">Share thread</p>
          {reason && <p className="sy-share-note">{reason}</p>}
          {view?.shared && (
            <p className="sy-share-note">
              {role || "member"}
              {view.thread ? ` · key epoch ${view.thread.key_epoch}` : ""}
              {!canPost(role) ? " · read only" : ""}
            </p>
          )}
          {error && <p className="sy-share-error">{error}</p>}
          {!view?.shared && view?.enabled && (
            <button
              type="button"
              className="sy-share-action"
              disabled={busy}
              onClick={() => void run(`/api/threads/${encodeURIComponent(threadId)}/share`, {})}
            >
              Share this thread
            </button>
          )}
          {view?.shared && role === "owner" && (
            <>
              <label className="sy-share-label">
                Invite as
                <select value={inviteRole} onChange={(event) => setInviteRole(event.target.value)}>
                  <option value="editor">Editor</option>
                  <option value="viewer">Viewer</option>
                  <option value="owner">Owner</option>
                </select>
              </label>
              <button
                type="button"
                className="sy-share-action"
                disabled={busy}
                onClick={() => void run(
                  `/api/threads/${encodeURIComponent(threadId)}/share/invite`,
                  { role: inviteRole },
                ).then((payload) => {
                  if (payload && typeof payload.invite === "string") setInvite(payload.invite);
                })}
              >
                Create invite link
              </button>
              {invite && <textarea className="sy-share-invite" readOnly value={invite} />}
            </>
          )}
          {view?.shared && (
            <ul className="sy-share-members">
              {(view.members ?? []).filter((member) => member.status === "active").map((member) => (
                <li key={member.member_id}>
                  <span>{member.display_name || member.member_id.slice(0, 18)}</span>
                  <span>{member.kind === "agent" ? "agent" : member.role}</span>
                  {role === "owner" && member.member_id !== view.member_id && member.kind !== "agent" && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void run(
                        `/api/threads/${encodeURIComponent(threadId)}/share/remove`,
                        { member_id: member.member_id },
                      )}
                    >
                      Remove
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
          <label className="sy-share-label">
            Join with an invite
            <input
              value={joinText}
              onChange={(event) => setJoinText(event.target.value)}
              placeholder="switchbay-share:v1…"
            />
          </label>
          <button
            type="button"
            className="sy-share-action"
            disabled={busy || !parseInvite(joinText)}
            onClick={() => {
              const token = parseInvite(joinText);
              if (!token) return;
              void run("/api/thread-sync/join", { invite: token });
            }}
          >
            Join
          </button>
        </div>
      )}
    </div>
  );
}

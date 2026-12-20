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

type Person = {
  member_id: string;
  display_name: string;
  handle: string;
};

type Profile = {
  id: string;
  name: string;
  instructions: string;
};

type Presence = {
  member_id: string;
  state: string;
  agent_name?: string;
};

type Draft = {
  id: string;
  text: string;
  status: string;
};

type Linked = {
  side_thread_id: string;
  group_thread_id: string;
  auto_post: boolean;
  drafts?: Draft[];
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
  profiles?: Profile[];
  linked?: Linked | null;
};

export default function ThreadShareButton({ threadId }: { threadId: string }) {
  const [open, setOpen] = useState(false);
  const [view, setView] = useState<ShareView | null>(null);
  const [inviteRole, setInviteRole] = useState("editor");
  const [invite, setInvite] = useState("");
  const [joinText, setJoinText] = useState("");
  const [query, setQuery] = useState("");
  const [people, setPeople] = useState<Person[]>([]);
  const [presence, setPresence] = useState<Presence[]>([]);
  const [agentName, setAgentName] = useState("");
  const [agentInstructions, setAgentInstructions] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    const response = await fetch(`/api/threads/${encodeURIComponent(threadId)}/share`);
    if (!response.ok) return;
    const next = await response.json() as ShareView;
    setView(next);
    if (next.shared) {
      const live = await fetch(`/api/threads/${encodeURIComponent(threadId)}/share/presence`, {
        method: "POST",
      });
      if (live.ok) {
        const body = await live.json() as { presence?: Presence[] };
        setPresence(body.presence ?? []);
      }
    }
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

  const search = async (value: string) => {
    setQuery(value);
    const response = await fetch("/api/thread-sync/directory", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ q: value }),
    });
    if (!response.ok) return;
    const body = await response.json() as { people?: Person[] };
    setPeople(body.people ?? []);
  };

  useEscToClose(() => setOpen(false), open);

  const role = view?.thread?.role ?? "";
  const reason = view ? statusReason(view) : "";
  const running = presence.filter((row) => row.state === "agent_running");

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
          {running.length > 0 && (
            <p className="sy-share-note">
              {running.map((row) => row.agent_name || "agent").join(", ")} running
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
                Add a colleague
                <input
                  value={query}
                  onChange={(event) => void search(event.target.value)}
                  placeholder="Search name or handle"
                />
              </label>
              <ul className="sy-share-members">
                {people.filter((person) => person.member_id !== view.member_id).map((person) => (
                  <li key={person.member_id}>
                    <span>{person.display_name || person.handle || person.member_id.slice(0, 18)}</span>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void run(
                        `/api/threads/${encodeURIComponent(threadId)}/share/add`,
                        { member_id: person.member_id, role: inviteRole },
                      )}
                    >
                      Add
                    </button>
                  </li>
                ))}
              </ul>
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
              {(view.members ?? []).filter((member) => member.status === "active").map((member) => {
                const live = presence.find((row) => row.member_id === member.member_id);
                return (
                  <li key={member.member_id}>
                    <span>{member.display_name || member.member_id.slice(0, 18)}</span>
                    <span>{member.kind === "agent" ? "agent" : member.role}</span>
                    {live && <span>{live.state === "agent_running" ? `${live.agent_name || "agent"} running` : live.state}</span>}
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
                );
              })}
            </ul>
          )}
          {view?.shared && canPost(role) && (
            <>
              <label className="sy-share-label">
                Shared agent
                <input
                  value={agentName}
                  onChange={(event) => setAgentName(event.target.value)}
                  placeholder="Reviewer"
                />
              </label>
              <label className="sy-share-label">
                Instructions
                <textarea
                  className="sy-share-invite"
                  value={agentInstructions}
                  onChange={(event) => setAgentInstructions(event.target.value)}
                />
              </label>
              <button
                type="button"
                className="sy-share-action"
                disabled={busy || !agentName.trim()}
                onClick={() => void run(
                  `/api/threads/${encodeURIComponent(threadId)}/share/agents`,
                  { name: agentName.trim(), instructions: agentInstructions },
                )}
              >
                Save shared agent
              </button>
              {(view.profiles ?? []).map((profile) => (
                <p key={profile.id} className="sy-share-note">@{profile.name}</p>
              ))}
              <button
                type="button"
                className="sy-share-action"
                disabled={busy}
                onClick={() => void run(`/api/threads/${encodeURIComponent(threadId)}/share/side`, {})}
              >
                Open personal agent
              </button>
            </>
          )}
          {view?.linked && (
            <>
              <p className="sy-share-note">Personal agent side-thread is open. Its turns stay on this machine.</p>
              <label className="sy-share-label">
                <span>
                  <input
                    type="checkbox"
                    checked={Boolean(view.linked.auto_post)}
                    onChange={(event) => void run(
                      `/api/threads/${encodeURIComponent(view.linked?.side_thread_id || threadId)}/share/side/auto-post`,
                      { enabled: event.target.checked },
                    )}
                  />
                  {" "}Auto-post concise updates
                </span>
              </label>
              {(view.linked.drafts ?? []).map((draft) => (
                <div key={draft.id}>
                  <p className="sy-share-note">{draft.text}</p>
                  <button
                    type="button"
                    className="sy-share-action"
                    disabled={busy}
                    onClick={() => void run(`/api/thread-sync/drafts/${encodeURIComponent(draft.id)}/post`, {})}
                  >
                    Post to group
                  </button>
                </div>
              ))}
            </>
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

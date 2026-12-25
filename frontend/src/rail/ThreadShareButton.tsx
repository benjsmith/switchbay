import { useCallback, useEffect, useState } from "react";
import { INVOKE_COST_HINT, canOpenLocalThread, canPost, joinedLocalThreadId, parseInvite, showShareButton, statusReason } from "../lib/threadShare";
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
  title?: string;
  visibility?: string;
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
  relay?: {
    active_url?: string;
    role?: string;
    ask_hosts?: boolean;
    published?: boolean;
    replica_seq?: number;
    standbys?: { member_id: string; url: string }[];
  } | null;
  members?: Member[];
  profiles?: Profile[];
  linked?: Linked | null;
  locals?: Linked[];
  invoke_hint?: string;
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
  const [localTitle, setLocalTitle] = useState("");
  const [invokeText, setInvokeText] = useState("");
  const [mergeTarget, setMergeTarget] = useState("");
  const [historyMode, setHistoryMode] = useState("future_only");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [visible, setVisible] = useState(false);
  const [copied, setCopied] = useState(false);

  const load = useCallback(async () => {
    const response = await fetch(`/api/threads/${encodeURIComponent(threadId)}/share`);
    if (!response.ok) return;
    const next = await response.json() as ShareView & { feature_enabled?: boolean };
    setView(next);
    setVisible(showShareButton(next));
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
    void load();
  }, [load]);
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

  if (!visible) return null;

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
          {!view?.shared && view?.enabled && (
            <p className="sy-share-note">
              Sharing uses the sync server. The Switch Bay UI stays on this
              machine.
            </p>
          )}
          {view?.shared && (
            <p className="sy-share-note">
              You are {role || "a member"}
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
          <label className="sy-share-label">
            Paste an invite link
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
              void run("/api/thread-sync/join", { invite: token }).then((payload) => {
                const joined = joinedLocalThreadId(payload);
                if (!joined) return;
                setJoinText("");
                setOpen(false);
                window.dispatchEvent(new CustomEvent("sy:threads-changed"));
                window.dispatchEvent(new CustomEvent("sy:thread-joined", {
                  detail: { threadId: joined, kind: "structured-agent" },
                }));
              });
            }}
          >
            Join
          </button>
          {view?.shared && role === "owner" && (
            <>
              <label className="sy-share-label">
                Role for the next person
                <select value={inviteRole} onChange={(event) => setInviteRole(event.target.value)}>
                  <option value="editor">Editor — can post</option>
                  <option value="viewer">Viewer — read only</option>
                  <option value="owner">Owner — can invite and remove</option>
                </select>
              </label>
              <label className="sy-share-label">
                Add someone already on the sync server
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
              <button
                type="button"
                className="sy-share-action"
                disabled={busy}
                onClick={() => void run(
                  `/api/threads/${encodeURIComponent(threadId)}/share/invite`,
                  { role: inviteRole },
                ).then((payload) => {
                  if (payload && typeof payload.invite === "string") {
                    setInvite(payload.invite);
                    setCopied(false);
                  }
                })}
              >
                Create invite link
              </button>
              {invite && (
                <>
                  <textarea className="sy-share-invite" readOnly value={invite} />
                  <button
                    type="button"
                    className="sy-share-action"
                    onClick={() => {
                      void navigator.clipboard.writeText(invite).then(() => setCopied(true)).catch(() => {
                        setError("Could not copy the invite link.");
                      });
                    }}
                  >
                    {copied ? "Copied" : "Copy invite link"}
                  </button>
                  <p className="sy-share-note">
                    Send this link to the other person. It works once and
                    expires in 24 hours. They paste it into Join on their
                    own Switch Bay.
                  </p>
                </>
              )}
            </>
          )}
          {view?.shared && view.relay && (
            <div className="sy-share-note">
              <p>
                This thread syncs through {view.relay.active_url || view.thread?.server_url}.
                {view.relay.role === "replica" ? " This machine keeps an unpublished copy of the log." : ""}
                {view.relay.role === "relay" ? " This machine is the current relay." : ""}
              </p>
              {role === "owner" && (view.relay.standbys ?? []).length > 0 && (
                <label className="sy-share-label">
                  Move relay
                  <select
                    defaultValue=""
                    disabled={busy}
                    onChange={(event) => {
                      const url = event.target.value;
                      if (!url) return;
                      void run(
                        `/api/threads/${encodeURIComponent(threadId)}/share/move-relay`,
                        { relay_url: url },
                      );
                    }}
                  >
                    <option value="">Choose a standby</option>
                    {(view.relay.standbys ?? []).map((standby) => (
                      <option key={standby.url} value={standby.url}>{standby.url}</option>
                    ))}
                  </select>
                </label>
              )}
              {view.relay.ask_hosts && (
                <>
                  <p>
                    The current relay is unreachable and no standby is
                    reachable. You can ask members of this thread whether
                    someone already running Tailscale for Switch Bay can
                    host the path.
                  </p>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void run(
                      `/api/threads/${encodeURIComponent(threadId)}/share/ask-hosts`,
                    )}
                  >
                    Ask members to host
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void run(
                      `/api/threads/${encodeURIComponent(threadId)}/share/accept-host`,
                    )}
                  >
                    Host this thread on my tailnet
                  </button>
                </>
              )}
            </div>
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
                      <>
                        {member.role !== "owner" && (
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => void run(
                              `/api/threads/${encodeURIComponent(threadId)}/share/role`,
                              { member_id: member.member_id, role: "owner" },
                            )}
                          >
                            Make owner
                          </button>
                        )}
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void run(
                            `/api/threads/${encodeURIComponent(threadId)}/share/transfer`,
                            { member_id: member.member_id, keep_owner: false, transfer_hosting: true },
                          )}
                        >
                          Transfer
                        </button>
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
                      </>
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
                <div key={profile.id} className="sy-invoke-wrap">
                  <button
                    type="button"
                    className="sy-share-action"
                    title={view.invoke_hint || INVOKE_COST_HINT}
                    disabled={busy}
                    onClick={() => void run(
                      `/api/threads/${encodeURIComponent(threadId)}/share/invoke`,
                      { profile_id: profile.id, text: invokeText || `@${profile.name}` },
                    )}
                  >
                    Invoke @{profile.name}
                  </button>
                  <span className="sy-invoke-tip" role="tooltip">
                    {view.invoke_hint || INVOKE_COST_HINT}
                  </span>
                </div>
              ))}
              <label className="sy-share-label">
                Invoke prompt
                <input
                  value={invokeText}
                  onChange={(event) => setInvokeText(event.target.value)}
                  placeholder="@Reviewer please check"
                />
              </label>
            </>
          )}
          {canOpenLocalThread(view?.shared) && (
            <>
              <label className="sy-share-label">
                New local thread
                <input
                  value={localTitle}
                  onChange={(event) => setLocalTitle(event.target.value)}
                  placeholder="Planning"
                />
              </label>
              <button
                type="button"
                className="sy-share-action"
                disabled={busy}
                onClick={() => void run(
                  `/api/threads/${encodeURIComponent(threadId)}/share/side`,
                  { title: localTitle },
                )}
              >
                Open local thread
              </button>
            </>
          )}
          {(view?.locals ?? (view?.linked ? [view.linked] : [])).map((local) => (
            <div key={local.side_thread_id}>
              <p className="sy-share-note">
                {local.title || "Local thread"} stays on this machine.
              </p>
              <label className="sy-share-label">
                <span>
                  <input
                    type="checkbox"
                    checked={local.visibility === "visible"}
                    onChange={(event) => void run(
                      `/api/threads/${encodeURIComponent(local.side_thread_id)}/share/side/visibility`,
                      { visibility: event.target.checked ? "visible" : "private" },
                    )}
                  />
                  {" "}Visible to teammates
                </span>
              </label>
              {canPost(role) && (
                <label className="sy-share-label">
                  <span>
                    <input
                      type="checkbox"
                      checked={Boolean(local.auto_post)}
                      onChange={(event) => void run(
                        `/api/threads/${encodeURIComponent(local.side_thread_id)}/share/side/auto-post`,
                        { enabled: event.target.checked },
                      )}
                    />
                    {" "}Auto-post concise updates
                  </span>
                </label>
              )}
              {canPost(role) && (local.drafts ?? []).map((draft) => (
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
            </div>
          ))}
          {view?.shared && role === "owner" && (
            <>
              <label className="sy-share-label">
                Merge into thread id
                <input
                  value={mergeTarget}
                  onChange={(event) => setMergeTarget(event.target.value)}
                  placeholder="target local thread id"
                />
              </label>
              <label className="sy-share-label">
                History
                <select value={historyMode} onChange={(event) => setHistoryMode(event.target.value)}>
                  <option value="future_only">Future only</option>
                  <option value="full_history">Full history</option>
                </select>
              </label>
              <button
                type="button"
                className="sy-share-action"
                disabled={busy || !mergeTarget.trim()}
                onClick={() => void run(
                  `/api/threads/${encodeURIComponent(threadId)}/share/merge`,
                  { target_thread_id: mergeTarget.trim(), history_mode: historyMode },
                )}
              >
                Merge group threads
              </button>
            </>
          )}
        </div>
      )}
    </div>
  );
}

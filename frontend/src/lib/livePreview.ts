/** Live Preview tab helpers: URLs, sandbox, approval, and start flow. */

export const PREVIEW_SANDBOX =
  "allow-scripts allow-same-origin allow-forms allow-popups allow-modals allow-downloads";

export type PreviewDeclaredBy = {
  kind?: string;
  thread_id?: string;
};

export type PreviewServerRow = {
  id: string;
  title?: string;
  url?: string;
  default?: boolean;
  state?: string;
  approval_status?: string;
  approval_changes?: string[];
  resolved_scripts?: Record<string, string>;
  declared_by?: PreviewDeclaredBy;
  error?: string | null;
  log_tail?: string | null;
  command?: string[];
  cwd?: string;
  env?: Record<string, string>;
  static_dir?: string | null;
  resolvable?: boolean;
  allow_always_permitted?: boolean;
  fingerprint?: string;
};

export type PreviewDetectCandidate = {
  kind?: string;
  id?: string;
  title?: string;
  cwd?: string;
  ready_path?: string;
  command?: string[];
  static_dir?: string;
};

export type PreviewServersBody = {
  workspace_label?: string;
  preview_port?: number;
  default_url?: string | null;
  servers?: PreviewServerRow[];
  tabs?: unknown[];
  validation_issues?: { field?: string; reason?: string }[];
};

export function previewFrameUrl(
  server: PreviewServerRow | null | undefined,
  fallback?: string | null,
): string | null {
  if (server?.url) return server.url;
  return fallback || null;
}

export function previewBadgeState(server: PreviewServerRow | null | undefined): string {
  const state = String(server?.state || "stopped");
  if (state === "not_approved" || server?.approval_status === "denied") {
    return "not_approved";
  }
  if (["stopped", "starting", "running", "failed", "not_approved"].includes(state)) {
    return state;
  }
  return "stopped";
}

export function showPreviewIframe(server: PreviewServerRow | null | undefined): boolean {
  return previewBadgeState(server) === "running" && Boolean(previewFrameUrl(server));
}

export function approvalNeeded(server: PreviewServerRow | null | undefined): boolean {
  if (!server) return false;
  const status = String(server.approval_status || "");
  return status === "needs_approval" || status === "denied" || server.state === "not_approved";
}

export function allowAlwaysEnabled(server: PreviewServerRow | null | undefined): boolean {
  if (!server) return false;
  if (server.allow_always_permitted === false) return false;
  if (server.resolvable === false) return false;
  return true;
}

export function declaredByLabel(declared: PreviewDeclaredBy | null | undefined): string {
  if (!declared || declared.kind !== "agent") return "user";
  const thread = String(declared.thread_id || "").trim();
  return thread ? `agent ${thread}` : "agent";
}

export function envKeys(env: Record<string, string> | null | undefined): string[] {
  if (!env || typeof env !== "object") return [];
  return Object.keys(env).sort();
}

export function startPreviewPlan(servers: PreviewServerRow[] | unknown): {
  kind: "start_default" | "detect";
  serverId: string | null;
} {
  const rows = Array.isArray(servers) ? servers as PreviewServerRow[] : [];
  const declared = rows.find((row) => row && row.default) ?? rows[0];
  if (declared?.id) {
    return { kind: "start_default", serverId: declared.id };
  }
  return { kind: "detect", serverId: null };
}

export function candidateToServer(candidate: PreviewDetectCandidate | null | undefined): {
  id: string;
  title: string;
  cwd: string;
  ready_path: string;
  command?: string[];
  static_dir?: string;
  default: true;
} | null {
  if (!candidate || !candidate.id) return null;
  const out: {
    id: string;
    title: string;
    cwd: string;
    ready_path: string;
    command?: string[];
    static_dir?: string;
    default: true;
  } = {
    id: String(candidate.id),
    title: String(candidate.title || candidate.id),
    cwd: String(candidate.cwd || "."),
    ready_path: String(candidate.ready_path || "/"),
    default: true,
  };
  if (Array.isArray(candidate.command) && candidate.command.length > 0) {
    out.command = candidate.command.map(String);
  }
  if (candidate.static_dir) out.static_dir = String(candidate.static_dir);
  return out;
}

export function previewCustomTabBinding(
  serverId: string | null | undefined,
  servers: PreviewServerRow[] | unknown,
): { bound: boolean; server: PreviewServerRow | null; reason: string | null } {
  const id = String(serverId || "").trim();
  if (!id) {
    return { bound: false, server: null, reason: "No preview server bound" };
  }
  const rows = Array.isArray(servers) ? servers as PreviewServerRow[] : [];
  const server = rows.find((row) => row.id === id) ?? null;
  if (!server) {
    return {
      bound: false,
      server: null,
      reason: `Preview server \`${id}\` is not configured`,
    };
  }
  return { bound: true, server, reason: null };
}

export type PreviewFocus = {
  serverId?: string | null;
  candidate?: PreviewDetectCandidate | null;
  blank?: boolean;
};

let pendingFocus: PreviewFocus | null = null;
const focusListeners = new Set<(focus: PreviewFocus | null) => void>();

export function queuePreviewFocus(focus: PreviewFocus): void {
  pendingFocus = focus;
  for (const listener of focusListeners) listener(pendingFocus);
}

export function peekPreviewFocus(): PreviewFocus | null {
  return pendingFocus;
}

export function takePreviewFocus(): PreviewFocus | null {
  const current = pendingFocus;
  pendingFocus = null;
  return current;
}

export function subscribePreviewFocus(
  listener: (focus: PreviewFocus | null) => void,
): () => void {
  focusListeners.add(listener);
  return () => {
    focusListeners.delete(listener);
  };
}

export function resetPreviewFocus(): void {
  pendingFocus = null;
  focusListeners.clear();
}

export function commandLine(command: string[] | undefined): string {
  return (command || []).join(" ");
}

export function editedCommand(text: string): string[] {
  return text.trim().split(/\s+/).filter(Boolean);
}

export function approvalEditsDiffer(
  server: PreviewServerRow,
  commandText: string,
  cwd: string,
): boolean {
  return commandLine(server.command) !== commandText.trim()
    || (server.cwd || ".") !== (cwd.trim() || ".");
}

export type PreviewPostResult = {
  status: number;
  body: Record<string, unknown>;
};

export async function submitPreviewApproval(args: {
  server: PreviewServerRow;
  decision: "allow_once" | "allow_always" | "deny";
  commandText: string;
  cwd: string;
  post: (path: string, body: Record<string, unknown>) => Promise<PreviewPostResult>;
  reloadServer: (id: string) => Promise<PreviewServerRow | null>;
}): Promise<PreviewPostResult & { server: PreviewServerRow }> {
  let server = args.server;
  if (approvalEditsDiffer(server, args.commandText, args.cwd)) {
    const command = editedCommand(args.commandText);
    const declared = await args.post("/api/preview/declare", {
      server: {
        id: server.id,
        title: server.title || server.id,
        cwd: args.cwd.trim() || ".",
        command: command.length > 0 ? command : server.command,
        static_dir: server.static_dir ?? undefined,
        default: Boolean(server.default),
      },
    });
    if (declared.status >= 400) {
      return { ...declared, server };
    }
    const refreshed = await args.reloadServer(server.id);
    if (!refreshed?.fingerprint) {
      return {
        status: 409,
        body: { error: "fingerprint missing after edit", server: refreshed },
        server: refreshed || server,
      };
    }
    server = refreshed;
  }
  const approved = await args.post("/api/preview/approve", {
    server_id: server.id,
    decision: args.decision,
    expected_fingerprint: server.fingerprint,
  });
  const next = approved.body.server;
  return {
    ...approved,
    server: next && typeof next === "object" ? next as PreviewServerRow : server,
  };
}

export async function openLivePreviewFromOverview(
  switchToKind: (kind: string) => boolean,
): Promise<void> {
  const listed = await fetch("/api/preview/servers");
  const body = await listed.json().catch(() => ({})) as PreviewServersBody;
  const servers = Array.isArray(body.servers) ? body.servers : [];
  const plan = startPreviewPlan(servers);
  if (plan.kind === "start_default" && plan.serverId) {
    queuePreviewFocus({ serverId: plan.serverId });
    switchToKind("live-preview");
    await fetch("/api/preview/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ server_id: plan.serverId }),
    });
    return;
  }
  const detected = await fetch("/api/preview/detect", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({}),
  });
  const detectBody = await detected.json().catch(() => null) as
    | PreviewDetectCandidate
    | null;
  queuePreviewFocus({
    candidate: detectBody,
    blank: !detectBody,
  });
  switchToKind("live-preview");
}

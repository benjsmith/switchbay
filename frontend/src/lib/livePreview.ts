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
    return server?.approval_status === "denied" ? "not_approved" : "not_approved";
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

export async function openLivePreviewFromOverview(
  switchToKind: (kind: string) => boolean,
): Promise<void> {
  const listed = await fetch("/api/preview/servers");
  const body = await listed.json().catch(() => ({})) as PreviewServersBody;
  const servers = Array.isArray(body.servers) ? body.servers : [];
  const plan = startPreviewPlan(servers);
  switchToKind("live-preview");
  if (plan.kind === "start_default" && plan.serverId) {
    await fetch("/api/preview/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ server_id: plan.serverId }),
    });
    window.dispatchEvent(new CustomEvent("sy:preview-open", {
      detail: { serverId: plan.serverId },
    }));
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
  window.dispatchEvent(new CustomEvent("sy:preview-open", {
    detail: {
      candidate: detectBody,
      blank: !detectBody,
    },
  }));
}

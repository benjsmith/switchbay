import { useEffect, useState } from "react";

export type ActPolicy = {
  browser: boolean;
  computer: boolean;
  admin_allows: boolean;
  requested_browser?: boolean;
  requested_computer?: boolean;
  workspace?: string;
  model_warning?: string | null;
};

let state: ActPolicy = {
  browser: false,
  computer: false,
  admin_allows: true,
  model_warning: null,
};
let epoch = 0;
const listeners = new Set<() => void>();

export function workspaceKey(p?: string | null): string {
  return (p || "").replace(/\/+$/, "");
}

function notify(): void {
  listeners.forEach((fn) => fn());
}

function bump(): void {
  epoch += 1;
}

function policyFrom(next: Partial<ActPolicy>, fallbackWs?: string): ActPolicy {
  const ws = workspaceKey(next.workspace) || workspaceKey(fallbackWs) || state.workspace;
  return {
    browser: Boolean(next.browser),
    computer: Boolean(next.computer),
    admin_allows: next.admin_allows !== undefined ? Boolean(next.admin_allows) : state.admin_allows,
    requested_browser: next.requested_browser !== undefined ? Boolean(next.requested_browser) : next.requested_browser,
    requested_computer: next.requested_computer !== undefined ? Boolean(next.requested_computer) : next.requested_computer,
    workspace: ws,
    model_warning: typeof next.model_warning === "string" ? next.model_warning : null,
  };
}

export function getActPolicy(): ActPolicy {
  return state;
}

export function subscribeActPolicy(fn: () => void): () => void {
  listeners.add(fn);
  return () => { listeners.delete(fn); };
}

/** Hello / workspace switch: bind identity and replace policy. */
export function bindActPolicy(workspace: string, policy?: Partial<ActPolicy>): ActPolicy {
  const ws = workspaceKey(workspace) || workspace;
  state = {
    browser: Boolean(policy?.browser),
    computer: Boolean(policy?.computer),
    admin_allows: policy?.admin_allows !== undefined ? Boolean(policy.admin_allows) : true,
    requested_browser: policy?.requested_browser !== undefined ? Boolean(policy.requested_browser) : policy?.requested_browser,
    requested_computer: policy?.requested_computer !== undefined ? Boolean(policy.requested_computer) : policy?.requested_computer,
    workspace: ws || undefined,
    model_warning: typeof policy?.model_warning === "string" ? policy.model_warning : null,
  };
  bump();
  notify();
  return state;
}

export function applyActPolicy(next: Partial<ActPolicy>): ActPolicy {
  const incoming = workspaceKey(next.workspace);
  const current = workspaceKey(state.workspace);
  if (incoming && current && incoming !== current) {
    return state;
  }
  state = policyFrom(next, state.workspace);
  bump();
  notify();
  return state;
}

function beginRequest(explicitWs?: string): { epoch: number; workspace?: string } {
  bump();
  return {
    epoch,
    workspace: workspaceKey(explicitWs) || workspaceKey(state.workspace) || undefined,
  };
}

function isStale(req: { epoch: number; workspace?: string }): boolean {
  if (req.epoch !== epoch) return true;
  const now = workspaceKey(state.workspace);
  const was = workspaceKey(req.workspace);
  if (was && now && was !== now) return true;
  return false;
}

function scopedGetUrl(workspace?: string): string {
  const ws = workspaceKey(workspace);
  if (!ws) return "/api/act-policy";
  return `/api/act-policy?workspace=${encodeURIComponent(ws)}`;
}

export async function loadActPolicy(workspace?: string): Promise<ActPolicy> {
  const req = beginRequest(workspace);
  const r = await fetch(scopedGetUrl(req.workspace));
  const body = (await r.json().catch(() => ({}))) as ActPolicy;
  if (isStale(req)) return getActPolicy();
  if (!r.ok) return getActPolicy();
  const bodyWs = workspaceKey(body.workspace);
  if (bodyWs && req.workspace && bodyWs !== req.workspace) return getActPolicy();
  return applyActPolicy({ ...body, workspace: req.workspace || body.workspace });
}

export async function setActMode(
  mode: "browser" | "computer",
  enabled: boolean,
): Promise<ActPolicy> {
  const req = beginRequest();
  const payload: Record<string, unknown> = { [mode]: enabled };
  if (req.workspace) payload.workspace = req.workspace;
  const r = await fetch("/api/act-policy", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const body = (await r.json().catch(() => ({}))) as ActPolicy & { error?: string };
  if (isStale(req)) return getActPolicy();
  const bodyWs = workspaceKey(body.workspace);
  if (bodyWs && req.workspace && bodyWs !== req.workspace) return getActPolicy();
  if (!r.ok) {
    const err = new Error(body.error || `HTTP ${r.status}`);
    (err as Error & { policy: ActPolicy }).policy = getActPolicy();
    throw err;
  }
  return applyActPolicy({
    browser: Boolean(body.browser),
    computer: Boolean(body.computer),
    admin_allows: body.admin_allows !== undefined ? Boolean(body.admin_allows) : state.admin_allows,
    requested_browser: body.requested_browser,
    requested_computer: body.requested_computer,
    workspace: req.workspace || body.workspace,
    model_warning: typeof body.model_warning === "string" ? body.model_warning : null,
  });
}

export function useActPolicy(): ActPolicy {
  const [s, setS] = useState<ActPolicy>(state);
  useEffect(() => subscribeActPolicy(() => setS({ ...getActPolicy() })), []);
  return s;
}

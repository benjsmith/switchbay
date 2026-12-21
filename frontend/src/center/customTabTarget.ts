/** Target resolution and unbound-state copy for custom tabs. */

import type { CustomTabTarget, CustomTabTargetStatus, TabSpec } from "../ws";

const RESERVED_USER_KINDS = new Set([
  "terminal",
  "markdown",
  "report",
  "comms",
  "intro",
  "html-deck",
  "report-doc",
  "history",
  "thrusters",
  "library",
  "graph",
  "duckdb",
  "univer",
  "vega",
  "sketch",
  "projects",
  "agents",
  "schedules",
  "owid",
  "pack.file-list",
]);

const SERVER_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$/;
const REPORT_SLUG_RE = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,80}$/;
const WIN_DRIVE_RE = /^[A-Za-z]:\//;

export type PreviewServer = { id: string; title: string };

export function isCustomTab(tab: TabSpec | null | undefined): boolean {
  if (!tab) return false;
  if (tab.kind === "custom") return true;
  if (tab.target) return true;
  if (tab.source && tab.source !== "user") return false;
  return Boolean(tab.kind) && !RESERVED_USER_KINDS.has(tab.kind);
}

export function normalizeFileTargetPath(raw: string): string | null {
  const trimmed = (raw || "").trim();
  if (!trimmed || trimmed.includes("\0")) return null;
  const p = trimmed.replace(/\\/g, "/");
  if (p.startsWith("/") || p.startsWith("~") || WIN_DRIVE_RE.test(p)) return null;
  const parts = p.split("/").filter((seg) => seg && seg !== ".");
  if (parts.length === 0 || parts.some((seg) => seg === "..")) return null;
  return parts.join("/");
}

export function parseCustomTabTarget(raw: unknown): CustomTabTarget | null {
  if (!raw || typeof raw !== "object") return null;
  const obj = raw as Record<string, unknown>;
  const type = String(obj.type || "").trim();
  if (type === "preview") {
    const server = String(obj.server || "").trim();
    if (!SERVER_ID_RE.test(server)) return null;
    return { type: "preview", server };
  }
  if (type === "file") {
    const path = normalizeFileTargetPath(String(obj.path || ""));
    if (!path) return null;
    return { type: "file", path };
  }
  if (type === "report") {
    const slug = String(obj.slug || "").trim();
    if (!REPORT_SLUG_RE.test(slug)) return null;
    return { type: "report", slug };
  }
  return null;
}

export function unboundReason(tab: TabSpec, status?: CustomTabTargetStatus | null): string {
  if (status?.reason) return status.reason;
  if (!tab.target) return "No target bound";
  const parsed = parseCustomTabTarget(tab.target);
  if (!parsed) return "Invalid target";
  if (parsed.type === "file") return `File not found: \`${parsed.path}\``;
  if (parsed.type === "preview") {
    return `Preview server \`${parsed.server}\` is not configured`;
  }
  return `Report not found: \`${parsed.slug}\``;
}

export function isUnboundOrBroken(
  tab: TabSpec,
  status?: CustomTabTargetStatus | null,
): boolean {
  const state = status?.state ?? tab.target_status?.state;
  if (state === "bound") return false;
  if (state === "unbound" || state === "broken") return true;
  return !tab.target;
}

export function previewBindNote(servers: PreviewServer[] | unknown): string | null {
  if (Array.isArray(servers) && servers.length > 0) return null;
  return "No preview servers are declared in this workspace yet.";
}

export function fileBindPayload(path: string): CustomTabTarget | null {
  const normalized = normalizeFileTargetPath(path);
  if (!normalized) return null;
  return { type: "file", path: normalized };
}

export function previewBindPayload(server: string): CustomTabTarget | null {
  const id = (server || "").trim();
  if (!SERVER_ID_RE.test(id)) return null;
  return { type: "preview", server: id };
}

export function isHtmlPath(path: string): boolean {
  return /\.html?$/i.test(path);
}

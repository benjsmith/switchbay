/**Pure helpers for the share panel. The daemon does the cryptography. */

export type ShareRole = "owner" | "editor" | "viewer";

export type SyncStatus = {
  enabled: boolean;
  reason: string;
  lock: boolean;
  backend: string;
  backends: string[];
  server_url: string;
};

const INVITE_MARKER = "switchbay-share:v1.";

export function canPost(role: string | null | undefined): boolean {
  return role === "owner" || role === "editor";
}

/** Viewers may attach a private local thread; posting stays with editors. */
export function canOpenLocalThread(shared: boolean | null | undefined): boolean {
  return Boolean(shared);
}

/** Pull a share token out of a pasted link or a line of text. */
export function parseInvite(text: string): string | null {
  const trimmed = text.trim();
  const at = trimmed.indexOf(INVITE_MARKER);
  if (at < 0) return null;
  const token = trimmed.slice(at).split(/\s/)[0] ?? "";
  const rest = token.slice(INVITE_MARKER.length);
  if (!rest.includes(".")) return null;
  return token;
}

export const INVOKE_COST_HINT =
  "Invoking runs on your model and uses your token quota.";

export type PickerChild = {
  thread_id: string;
  title: string;
  selectable: boolean;
  own: boolean;
  visibility?: string;
};

export type PickerThread = {
  thread_id: string;
  title?: string | null;
  group?: boolean;
  children?: PickerChild[];
};

/** Own local threads first, then teammates' visible ones. */
export function orderedPickerChildren(children: PickerChild[] | undefined): PickerChild[] {
  const rows = children ?? [];
  return [
    ...rows.filter((row) => row.own),
    ...rows.filter((row) => !row.own),
  ];
}

export function canSelectPickerChild(child: PickerChild): boolean {
  return Boolean(child.own && child.selectable);
}

/** TTS in a shared thread speaks only a local run, or a shared agent this member invoked. */
export function shouldSpeakShared(opts: {
  senderKind?: string;
  invokedBy?: string;
  selfId?: string;
  localRun?: boolean;
}): boolean {
  if (opts.localRun) return true;
  return opts.senderKind === "agent" && Boolean(opts.invokedBy) && opts.invokedBy === opts.selfId;
}

export function statusReason(status: Pick<SyncStatus, "enabled" | "reason">): string {
  if (status.enabled) return "";
  switch (status.reason) {
    case "disabled_by_policy":
      return "Thread sharing is turned off by your organisation.";
    case "no_sync_server":
      return "Set a sync server URL before sharing a thread.";
    case "backend_unavailable":
      return "That sync backend is not available in this version.";
    case "backend_not_allowed":
      return "That sync backend is not allowed.";
    default:
      return "Thread sharing is not available.";
  }
}

/**
 * When policy locks the server, a different URL is rejected.
 * Returns the URL to save, or null when the edit is not allowed.
 */
export function lockedUrl(
  status: Pick<SyncStatus, "lock" | "server_url">,
  next: string,
): string | null {
  const cleaned = next.trim().replace(/\/+$/, "");
  if (!status.lock) return cleaned;
  const locked = status.server_url.replace(/\/+$/, "");
  if (cleaned !== locked) return null;
  return locked;
}

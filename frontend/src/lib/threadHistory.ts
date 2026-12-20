/** Helpers for shared-thread kill confirmation and `/thread-history`. */

export const SHARED_KILL_CONFIRM =
  "Archive this shared thread? It leaves the switcher and stays in history. Sync pauses until you revive it with /thread-history.";

export type HistoryEntry = {
  index: number;
  thread_id: string;
  short_id: string;
  title: string;
  description: string;
};

export type ThreadHistoryCommand =
  | { action: "list" }
  | { action: "revive"; target: string }
  | { action: "error"; reason: string };

export function needsSharedKillConfirm(thread: { group?: boolean } | null | undefined): boolean {
  return Boolean(thread?.group);
}

export function parseThreadHistory(input: string): ThreadHistoryCommand | null {
  const trimmed = input.trim();
  const match = trimmed.match(/^\/thread-?history(?:\s+(.*))?$/i);
  if (!match) return null;
  const args = (match[1] ?? "").trim();
  if (!args || args.toLowerCase() === "list") return { action: "list" };
  const parts = args.split(/\s+/, 1);
  const verb = (parts[0] ?? "").toLowerCase();
  const rest = args.slice(parts[0]?.length ?? 0).trim();
  if (verb === "list") return { action: "list" };
  if (verb === "revive") {
    if (!rest) return { action: "error", reason: "revive needs a list number, thread id, or name" };
    return { action: "revive", target: unquoteHistoryTarget(rest) };
  }
  return { action: "error", reason: "use list or revive" };
}

export function unquoteHistoryTarget(target: string): string {
  const text = target.trim();
  if (text.length >= 2) {
    const first = text[0];
    const last = text[text.length - 1];
    if ((first === "\"" || first === "'") && first === last) {
      return text.slice(1, -1).trim();
    }
  }
  return text;
}

/** Selecting a History row revives that thread and leaves the transient tab. */
export function historySelectionRevive(entry: Pick<HistoryEntry, "thread_id">): {
  thread_id: string;
  close_tab: true;
} {
  return { thread_id: entry.thread_id, close_tab: true };
}

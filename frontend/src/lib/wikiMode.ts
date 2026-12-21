/** Wiki-off helpers shared by the shell and Settings. */

export type WikiModeView = {
  workspace_kind?: string;
  wiki?: { enabled?: boolean };
};

export function wikiEnabled(mode: WikiModeView | null | undefined): boolean {
  if (mode?.wiki && typeof mode.wiki.enabled === "boolean") {
    return mode.wiki.enabled;
  }
  return mode?.workspace_kind !== "plain";
}

export function wikiIsOff(mode: WikiModeView | null | undefined): boolean {
  return !wikiEnabled(mode);
}

export function shouldFetchWikiHealthPending(
  mode: WikiModeView | null | undefined,
): boolean {
  return wikiEnabled(mode);
}

export function dropWikiHealthEntries<T extends { source?: string }>(
  entries: T[],
  mode: WikiModeView | null | undefined,
): T[] {
  if (!wikiIsOff(mode)) return entries;
  return entries.filter((entry) => entry.source !== "wiki_health");
}

export function wikiToggleBody(enabled: boolean): { enabled: boolean } {
  return { enabled };
}

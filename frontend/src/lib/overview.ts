/** Overview-tab helpers: landing tab, preview empty state, editor setting. */

import { wikiEnabled, type WikiModeView } from "./wikiMode.ts";

export type OverviewTab = {
  id?: string;
  kind?: string;
};

export type OverviewMode = WikiModeView & {
  tabs?: OverviewTab[];
  product?: { landing_tab?: string | null; defaults?: { landing_tab?: string | null } };
};

export type EditorExternal = {
  preset: string | null;
  command: string | null;
  url: string | null;
};

export const EDITOR_PRESETS = ["cursor", "vscode", "zed", "windsurf", "custom"] as const;

export const PREVIEW_EMPTY_HINT =
  "No preview servers are configured yet. Start Preview will detect a command or let you enter one.";

export function editorEmptyHint(tabs: Array<{ id?: string; kind?: string }> | null | undefined): string {
  const visible = Array.isArray(tabs) ? tabs : [];
  const graphVisible = visible.some((tab) => tab.id === "graph" || tab.kind === "graph");
  if (graphVisible) {
    return "Pick a page in the Browser, or click a node in the Graph tab, to edit it here.";
  }
  return "Pick a page in the Browser to edit it here.";
}

/** Tab to open after a profile switch, once that tab is visible. */
export function landingTabOnProfileSwitch(
  previousId: string | null,
  nextId: string,
  mode: OverviewMode | null | undefined,
  visibleTabIds: string[],
): string | null {
  if (!previousId || !nextId || previousId === nextId) return null;
  const landing = defaultLandingTabId(mode);
  if (landing && visibleTabIds.includes(landing)) return landing;
  return null;
}

export function defaultLandingTabId(mode: OverviewMode | null | undefined): string | null {
  const tabs = Array.isArray(mode?.tabs) ? mode.tabs : [];
  const landing = mode?.product?.landing_tab ?? mode?.product?.defaults?.landing_tab;
  if (landing) {
    const hit = tabs.find((tab) => tab.id === landing);
    if (hit?.id) return hit.id;
    if (landing === "live-preview") {
      const overview = tabs.find((tab) => tab.id === "overview" || tab.kind === "overview");
      if (overview?.id) return overview.id;
    }
  }
  if (!wikiEnabled(mode)) {
    const overview = tabs.find((tab) => tab.id === "overview" || tab.kind === "overview");
    if (overview?.id) return overview.id;
  }
  return tabs[0]?.id ?? null;
}

export function previewStartHint(previewServers: unknown): string | null {
  if (Array.isArray(previewServers) && previewServers.length > 0) return null;
  return PREVIEW_EMPTY_HINT;
}

/** Start Preview opens Live Preview: start a declared default, or detect. */
export function startPreviewAction(previewServers: unknown): {
  hint: string | null;
  scrollToPreview: boolean;
  detect: boolean;
} {
  const hint = previewStartHint(previewServers);
  return {
    hint,
    scrollToPreview: false,
    detect: hint !== null,
  };
}

export function editorExternalConfigured(value: unknown): boolean {
  if (!value || typeof value !== "object") return false;
  const preset = (value as { preset?: unknown }).preset;
  return typeof preset === "string" && (EDITOR_PRESETS as readonly string[]).includes(preset);
}

export function overviewWikiLabel(wiki: { enabled?: boolean; location?: string | null } | null | undefined): string {
  if (wiki?.enabled) {
    return wiki.location ? `Wiki enabled at ${wiki.location}` : "Wiki enabled";
  }
  return "Wiki is off for this workspace";
}

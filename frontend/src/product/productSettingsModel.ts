import type { ProductView } from "../ws";

export const TAB_IDS = [
  "graph", "editor", "table", "spreadsheet", "plot", "sketch",
  "library", "overview", "live-preview", "projects", "agents",
] as const;
export const DESK_IDS = ["auto", "curate", "projects", "code", "deck", "research", "rca"] as const;
export const SETTINGS_IDS = ["voice", "agents", "workspace", "sharing"] as const;

export const TAB_LABELS: Record<string, string> = {
  graph: "Graph", editor: "Editor", table: "Table", spreadsheet: "Spreadsheet",
  plot: "Plot", sketch: "Sketch", library: "Library", overview: "Overview",
  "live-preview": "Live Preview", projects: "Projects", agents: "Agents",
};
export const DESK_LABELS: Record<string, string> = {
  auto: "Auto", curate: "Curate", projects: "Work", code: "Code",
  deck: "Deck", research: "Research", rca: "RCA",
};
export const SETTINGS_LABELS: Record<string, string> = {
  voice: "Voice", agents: "Agents", workspace: "Workspace", sharing: "Sharing",
};

export const PRESET_IDS = ["full", "coding", "science", "engineering", "helper"] as const;

export type ProductSettingsDraft = {
  display_name: string;
  color_light: string;
  color_dark: string;
  ui_mode: "power" | "zen";
  ui_mode_lock: boolean;
  wiki: boolean | null;
  graph: boolean;
  landing_tab: string;
  sharing_emphasis: boolean;
  hide_tabs: string[];
  hide_desks: string[];
  hide_settings: string[];
  curator_guidance: string;
};

export function isPresetId(id: string): boolean {
  return (PRESET_IDS as readonly string[]).includes(id);
}

export function draftFrom(product: ProductView): ProductSettingsDraft {
  const defaults = product.defaults ?? {};
  const hideTabs = [...(product.tabs?.hide ?? [])];
  const graph = defaults.graph !== false && !hideTabs.includes("graph");
  return {
    display_name: product.display_name,
    color_light: product.color?.light ?? "#2f9874",
    color_dark: product.color?.dark ?? "#6be8b3",
    ui_mode: defaults.ui_mode === "zen" ? "zen" : "power",
    ui_mode_lock: Boolean(defaults.ui_mode_lock),
    wiki: defaults.wiki ?? null,
    graph,
    landing_tab: defaults.landing_tab ?? "",
    sharing_emphasis: Boolean(defaults.sharing_emphasis),
    hide_tabs: hideTabs.filter((id) => id !== "graph" || !graph),
    hide_desks: [...(product.desks?.hide ?? [])],
    hide_settings: [...(product.settings?.hide ?? product.settings_hide ?? [])],
    curator_guidance: product.curator_guidance ?? "",
  };
}

export function definitionFrom(draft: ProductSettingsDraft, product: ProductView) {
  const hideTabs = draft.graph
    ? draft.hide_tabs.filter((id) => id !== "graph")
    : [...new Set([...draft.hide_tabs, "graph"])];
  return {
    display_name: draft.display_name,
    color: { light: draft.color_light, dark: draft.color_dark },
    tabs: {
      show: TAB_IDS.filter((id) => !hideTabs.includes(id)),
      hide: hideTabs,
    },
    desks: {
      emphasize: product.desks?.emphasize ?? [],
      hide: draft.hide_desks,
    },
    settings: { hide: draft.hide_settings },
    defaults: {
      ui_mode: draft.ui_mode,
      ui_mode_lock: draft.ui_mode_lock,
      wiki: draft.wiki,
      graph: draft.graph,
      landing_tab: draft.landing_tab || null,
      sharing_emphasis: draft.sharing_emphasis,
    },
    curator_guidance: draft.curator_guidance,
  };
}

export function tabShown(draft: ProductSettingsDraft, id: string): boolean {
  if (id === "graph") return draft.graph;
  return !draft.hide_tabs.includes(id);
}

export function draftsEqual(a: ProductSettingsDraft, b: ProductSettingsDraft): boolean {
  return JSON.stringify(normalizeDraft(a)) === JSON.stringify(normalizeDraft(b));
}

function normalizeDraft(draft: ProductSettingsDraft) {
  return {
    ...draft,
    hide_tabs: [...draft.hide_tabs].sort(),
    hide_desks: [...draft.hide_desks].sort(),
    hide_settings: [...draft.hide_settings].sort(),
    landing_tab: draft.landing_tab || "",
  };
}

export function draftFromDefinition(defn: Record<string, unknown> | undefined, fallback: ProductView): ProductSettingsDraft {
  if (!defn) return draftFrom(fallback);
  const defaults = (defn.defaults ?? {}) as ProductView["defaults"];
  const tabs = (defn.tabs ?? {}) as ProductView["tabs"];
  const desks = (defn.desks ?? {}) as ProductView["desks"];
  const settings = (defn.settings ?? {}) as ProductView["settings"];
  const color = (defn.color ?? fallback.color) as ProductView["color"];
  return draftFrom({
    ...fallback,
    display_name: String(defn.display_name ?? fallback.display_name),
    color,
    defaults,
    tabs,
    desks,
    settings,
    curator_guidance: String(defn.curator_guidance ?? ""),
    settings_hide: settings?.hide,
  });
}

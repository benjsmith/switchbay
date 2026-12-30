import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import type { ProductView } from "../ws";
import { readProductSettingsLayout } from "./productSettingsLayout";
import ProductSettingsLayouts from "./ProductSettingsLayouts";

type Props = {
  open: boolean;
  product: ProductView;
  onClose: () => void;
  onSaved: (next: ProductView) => void;
};

const TAB_IDS = [
  "graph", "editor", "table", "spreadsheet", "plot", "sketch",
  "library", "overview", "live-preview", "projects", "agents",
];
const DESK_IDS = ["auto", "curate", "projects", "code", "deck", "research", "rca"];
const SETTINGS_IDS = ["voice", "agents", "workspace", "sharing"];
const TAB_LABELS: Record<string, string> = {
  graph: "Graph", editor: "Editor", table: "Table", spreadsheet: "Spreadsheet",
  plot: "Plot", sketch: "Sketch", library: "Library", overview: "Overview",
  "live-preview": "Live Preview", projects: "Projects", agents: "Agents",
};
const DESK_LABELS: Record<string, string> = {
  auto: "Auto", curate: "Curate", projects: "Work", code: "Code",
  deck: "Deck", research: "Research", rca: "RCA",
};
const SETTINGS_LABELS: Record<string, string> = {
  voice: "Voice", agents: "Agents", workspace: "Workspace", sharing: "Sharing",
};

type Draft = {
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

function draftFrom(product: ProductView): Draft {
  const defaults = product.defaults ?? {};
  return {
    display_name: product.display_name,
    color_light: product.color?.light ?? "#2f9874",
    color_dark: product.color?.dark ?? "#6be8b3",
    ui_mode: defaults.ui_mode === "zen" ? "zen" : "power",
    ui_mode_lock: Boolean(defaults.ui_mode_lock),
    wiki: defaults.wiki ?? null,
    graph: defaults.graph !== false,
    landing_tab: defaults.landing_tab ?? "",
    sharing_emphasis: Boolean(defaults.sharing_emphasis),
    hide_tabs: [...(product.tabs?.hide ?? [])],
    hide_desks: [...(product.desks?.hide ?? [])],
    hide_settings: [...(product.settings?.hide ?? product.settings_hide ?? [])],
    curator_guidance: product.curator_guidance ?? "",
  };
}

export default function ProductSettingsModal({ open, product, onClose, onSaved }: Props) {
  const layout = readProductSettingsLayout();
  if (layout !== "current") {
    return (
      <ProductSettingsLayouts
        open={open}
        product={product}
        onClose={onClose}
        onSaved={onSaved}
        layout={layout}
      />
    );
  }
  return (
    <CurrentProductSettingsModal
      open={open}
      product={product}
      onClose={onClose}
      onSaved={onSaved}
    />
  );
}

function CurrentProductSettingsModal({ open, product, onClose, onSaved }: Props) {
  const [draft, setDraft] = useState<Draft>(() => draftFrom(product));
  const [scope, setScope] = useState<"workspace" | "global">(
    product.scope === "workspace" ? "workspace" : "global",
  );
  const [warnPeers, setWarnPeers] = useState<string[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const warnRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (warnPeers) warnRef.current?.scrollIntoView({ block: "nearest" });
  }, [warnPeers]);

  useEffect(() => {
    if (!open) return;
    setDraft(draftFrom(product));
    setScope(product.scope === "workspace" ? "workspace" : "global");
    setWarnPeers(null);
    setError(null);
  }, [open, product]);

  const definition = useMemo(() => ({
    display_name: draft.display_name,
    color: { light: draft.color_light, dark: draft.color_dark },
    tabs: {
      show: TAB_IDS.filter((id) => !draft.hide_tabs.includes(id) || (id === "graph" && draft.graph)),
      hide: draft.hide_tabs.filter((id) => !(id === "graph" && draft.graph)),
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
  }), [draft, product.desks?.emphasize]);

  if (!open) return null;

  const toggleList = (key: "hide_tabs" | "hide_desks" | "hide_settings", id: string) => {
    setDraft((cur) => {
      const have = new Set(cur[key]);
      if (have.has(id)) have.delete(id);
      else have.add(id);
      return { ...cur, [key]: [...have] };
    });
  };

  const save = async (move: boolean | null) => {
    setBusy(true);
    setError(null);
    try {
      const resp = await fetch("/api/product/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          scope,
          definition,
          ...(move === null ? {} : { move_workspace_scoped: move }),
        }),
      });
      const body = await resp.json() as ProductView & { warning?: string; workspaces?: string[]; error?: string };
      if (!resp.ok) {
        setError(body.error || "save failed");
        return;
      }
      if (body.warning === "workspace_scoped") {
        setWarnPeers(body.workspaces ?? []);
        return;
      }
      onSaved(body);
      onClose();
    } finally {
      setBusy(false);
    }
  };

  return createPortal(
    <div className="sy-confirm-backdrop" onClick={onClose}>
      <div
        className="sy-confirm sy-product-settings"
        role="dialog"
        aria-labelledby="sy-product-settings-title"
        data-testid="product-settings-modal"
        onClick={(e) => e.stopPropagation()}
      >
        <div id="sy-product-settings-title" className="sy-confirm-title">
          {product.display_name} profile
        </div>
        <div className="sy-product-settings-body">
        <label className="sy-product-field">
          Display name
          <input
            value={draft.display_name}
            onChange={(e) => setDraft({ ...draft, display_name: e.target.value })}
          />
        </label>
        <div className="sy-product-field-row">
          <label className="sy-product-field">
            Light colour
            <input
              value={draft.color_light}
              onChange={(e) => setDraft({ ...draft, color_light: e.target.value })}
            />
          </label>
          <label className="sy-product-field">
            Dark colour
            <input
              value={draft.color_dark}
              onChange={(e) => setDraft({ ...draft, color_dark: e.target.value })}
            />
          </label>
        </div>
        <fieldset className="sy-product-fieldset">
          <legend>Tabs hidden by default</legend>
          {TAB_IDS.map((id) => (
            <label key={id} className="sy-product-check">
              <input
                type="checkbox"
                checked={draft.hide_tabs.includes(id) && !(id === "graph" && draft.graph)}
                onChange={() => {
                  if (id === "graph") {
                    setDraft({ ...draft, graph: draft.hide_tabs.includes("graph") });
                  }
                  toggleList("hide_tabs", id);
                }}
              />
              {TAB_LABELS[id] ?? id}
            </label>
          ))}
        </fieldset>
        <label className="sy-product-check">
          <input
            type="checkbox"
            checked={draft.graph}
            data-testid="product-graph-toggle"
            onChange={(e) => setDraft({
              ...draft,
              graph: e.target.checked,
              hide_tabs: e.target.checked
                ? draft.hide_tabs.filter((id) => id !== "graph")
                : [...new Set([...draft.hide_tabs, "graph"])],
            })}
          />
          Graph on
        </label>
        <fieldset className="sy-product-fieldset">
          <legend>Desks hidden by default</legend>
          {DESK_IDS.map((id) => (
            <label key={id} className="sy-product-check">
              <input
                type="checkbox"
                checked={draft.hide_desks.includes(id)}
                onChange={() => toggleList("hide_desks", id)}
              />
              {DESK_LABELS[id] ?? id}
            </label>
          ))}
        </fieldset>
        <fieldset className="sy-product-fieldset">
          <legend>Settings groups hidden by default</legend>
          {SETTINGS_IDS.map((id) => (
            <label key={id} className="sy-product-check">
              <input
                type="checkbox"
                checked={draft.hide_settings.includes(id)}
                onChange={() => toggleList("hide_settings", id)}
              />
              {SETTINGS_LABELS[id] ?? id}
            </label>
          ))}
        </fieldset>
        <label className="sy-product-field">
          Wiki default
          <select
            data-testid="product-wiki-default"
            value={draft.wiki === null ? "unset" : draft.wiki ? "on" : "off"}
            onChange={(e) => {
              const value = e.target.value;
              setDraft({
                ...draft,
                wiki: value === "unset" ? null : value === "on",
              });
            }}
          >
            <option value="unset">Unset</option>
            <option value="on">On</option>
            <option value="off">Off</option>
          </select>
        </label>
        <label className="sy-product-field">
          Cockpit
          <select
            value={draft.ui_mode}
            disabled={draft.ui_mode_lock}
            onChange={(e) => setDraft({ ...draft, ui_mode: e.target.value === "zen" ? "zen" : "power" })}
          >
            <option value="power">Power</option>
            <option value="zen">Zen</option>
          </select>
        </label>
        <label className="sy-product-check">
          <input
            type="checkbox"
            checked={draft.ui_mode_lock}
            onChange={(e) => setDraft({ ...draft, ui_mode_lock: e.target.checked })}
          />
          Lock cockpit
        </label>
        <label className="sy-product-field">
          Landing tab
          <input
            value={draft.landing_tab}
            onChange={(e) => setDraft({ ...draft, landing_tab: e.target.value })}
          />
        </label>
        <label className="sy-product-check">
          <input
            type="checkbox"
            checked={draft.sharing_emphasis}
            onChange={(e) => setDraft({ ...draft, sharing_emphasis: e.target.checked })}
          />
          Emphasize sharing
        </label>
        <label className="sy-product-field">
          Curator guidance
          <textarea
            rows={3}
            value={draft.curator_guidance}
            onChange={(e) => setDraft({ ...draft, curator_guidance: e.target.value })}
          />
        </label>
        <div className="sy-product-scope" role="group" aria-label="Save scope">
          <button
            type="button"
            className={scope === "workspace" ? "sy-product-scope--on" : ""}
            data-testid="product-scope-workspace"
            onClick={() => setScope("workspace")}
          >
            Workspace
          </button>
          <button
            type="button"
            className={scope === "global" ? "sy-product-scope--on" : ""}
            data-testid="product-scope-global"
            onClick={() => setScope("global")}
          >
            Global
          </button>
        </div>
        {error && <p className="sy-product-error">{error}</p>}
        {warnPeers && (
          <div className="sy-product-warn" data-testid="product-global-warning" ref={warnRef}>
            <p>
              Some workspaces on this profile use Workspace scope.
              Move them to the Global customization?
            </p>
          </div>
        )}
        </div>
        <div className="sy-confirm-actions">
          {warnPeers ? (
            <>
              <button type="button" data-testid="product-global-no" onClick={() => void save(false)}>No</button>
              <button type="button" data-testid="product-global-yes" onClick={() => void save(true)}>Yes</button>
            </>
          ) : (
            <>
              <button type="button" onClick={onClose}>Cancel</button>
              <button
                type="button"
                data-testid="product-settings-save"
                disabled={busy || Boolean(product.locked)}
                onClick={() => void save(null)}
              >
                Save
              </button>
            </>
          )}
        </div>
      </div>
    </div>,
    document.body,
  );
}

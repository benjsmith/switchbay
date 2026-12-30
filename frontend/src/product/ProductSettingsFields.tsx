import type { ProductSettingsDraft } from "./productSettingsModel";
import {
  DESK_IDS, DESK_LABELS, SETTINGS_IDS, SETTINGS_LABELS, TAB_IDS, TAB_LABELS, tabShown,
} from "./productSettingsModel";

type DraftProps = {
  draft: ProductSettingsDraft;
  setDraft: (next: ProductSettingsDraft) => void;
  locked: boolean;
  setTabShown: (id: string, shown: boolean) => void;
  toggleHide: (key: "hide_tabs" | "hide_desks" | "hide_settings", id: string) => void;
};

export function IdentityFields({ draft, setDraft, locked }: Pick<DraftProps, "draft" | "setDraft" | "locked">) {
  return (
    <div className="sy-ps-grid-2">
      <label className="sy-ps-field sy-ps-span-2">
        Display name
        <input
          value={draft.display_name}
          disabled={locked}
          onChange={(e) => setDraft({ ...draft, display_name: e.target.value })}
        />
      </label>
      <label className="sy-ps-field">
        Light colour
        <span className="sy-ps-color">
          <input
            type="color"
            value={/^#[0-9a-fA-F]{6}$/.test(draft.color_light) ? draft.color_light : "#2f9874"}
            disabled={locked}
            onChange={(e) => setDraft({ ...draft, color_light: e.target.value })}
            aria-label="Light colour swatch"
          />
          <input
            value={draft.color_light}
            disabled={locked}
            onChange={(e) => setDraft({ ...draft, color_light: e.target.value })}
          />
        </span>
      </label>
      <label className="sy-ps-field">
        Dark colour
        <span className="sy-ps-color">
          <input
            type="color"
            value={/^#[0-9a-fA-F]{6}$/.test(draft.color_dark) ? draft.color_dark : "#6be8b3"}
            disabled={locked}
            onChange={(e) => setDraft({ ...draft, color_dark: e.target.value })}
            aria-label="Dark colour swatch"
          />
          <input
            value={draft.color_dark}
            disabled={locked}
            onChange={(e) => setDraft({ ...draft, color_dark: e.target.value })}
          />
        </span>
      </label>
    </div>
  );
}

export function SurfaceFields({ draft, locked, setTabShown, toggleHide }: Omit<DraftProps, "setDraft">) {
  return (
    <div className="sy-ps-stack">
      <fieldset className="sy-ps-fieldset" disabled={locked}>
        <div className="sy-ps-legend">Tabs shown</div>
        <div className="sy-ps-checks">
          {TAB_IDS.map((id) => (
            <label key={id} className="sy-ps-check">
              <input
                type="checkbox"
                checked={tabShown(draft, id)}
                data-testid={id === "graph" ? "product-graph-toggle" : undefined}
                onChange={(e) => setTabShown(id, e.target.checked)}
              />
              {TAB_LABELS[id]}
            </label>
          ))}
        </div>
      </fieldset>
      <fieldset className="sy-ps-fieldset" disabled={locked}>
        <div className="sy-ps-legend">Desks shown</div>
        <div className="sy-ps-checks">
          {DESK_IDS.map((id) => (
            <label key={id} className="sy-ps-check">
              <input
                type="checkbox"
                checked={!draft.hide_desks.includes(id)}
                onChange={() => toggleHide("hide_desks", id)}
              />
              {DESK_LABELS[id]}
            </label>
          ))}
        </div>
      </fieldset>
      <fieldset className="sy-ps-fieldset" disabled={locked}>
        <div className="sy-ps-legend">Settings groups shown</div>
        <div className="sy-ps-checks">
          {SETTINGS_IDS.map((id) => (
            <label key={id} className="sy-ps-check">
              <input
                type="checkbox"
                checked={!draft.hide_settings.includes(id)}
                onChange={() => toggleHide("hide_settings", id)}
              />
              {SETTINGS_LABELS[id]}
            </label>
          ))}
        </div>
      </fieldset>
    </div>
  );
}

export function DefaultFields({ draft, setDraft, locked }: Pick<DraftProps, "draft" | "setDraft" | "locked">) {
  return (
    <div className="sy-ps-stack">
      <div className="sy-ps-grid-2">
        <label className="sy-ps-field">
          Cockpit
          <select
            value={draft.ui_mode}
            disabled={locked || draft.ui_mode_lock}
            onChange={(e) => setDraft({ ...draft, ui_mode: e.target.value === "zen" ? "zen" : "power" })}
          >
            <option value="power">Power</option>
            <option value="zen">Zen</option>
          </select>
        </label>
        <label className="sy-ps-field">
          Landing tab
          <select
            value={draft.landing_tab}
            disabled={locked}
            onChange={(e) => setDraft({ ...draft, landing_tab: e.target.value })}
          >
            <option value="">Profile default</option>
            {TAB_IDS.map((id) => (
              <option key={id} value={id}>{TAB_LABELS[id]}</option>
            ))}
          </select>
        </label>
      </div>
      <label className="sy-ps-check">
        <input
          type="checkbox"
          checked={draft.ui_mode_lock}
          disabled={locked}
          onChange={(e) => setDraft({ ...draft, ui_mode_lock: e.target.checked })}
        />
        Lock cockpit
      </label>
      <label className="sy-ps-check">
        <input
          type="checkbox"
          checked={draft.sharing_emphasis}
          disabled={locked}
          onChange={(e) => setDraft({ ...draft, sharing_emphasis: e.target.checked })}
        />
        Emphasize sharing
      </label>
    </div>
  );
}

export function WikiFields({ draft, setDraft, locked }: Pick<DraftProps, "draft" | "setDraft" | "locked">) {
  return (
    <div className="sy-ps-stack">
      <label className="sy-ps-field">
        Wiki default
        <select
          data-testid="product-wiki-default"
          value={draft.wiki === null ? "unset" : draft.wiki ? "on" : "off"}
          disabled={locked}
          onChange={(e) => {
            const value = e.target.value;
            setDraft({ ...draft, wiki: value === "unset" ? null : value === "on" });
          }}
        >
          <option value="unset">Unset</option>
          <option value="on">On</option>
          <option value="off">Off</option>
        </select>
      </label>
      <p className="sy-ps-note">
        Choosing a profile or turning wiki on writes the default meta-ontology
        when that file is absent. Extra node types get automatic graph and
        file-browser colours. An existing ontology file is left unchanged.
      </p>
      <label className="sy-ps-field">
        Curator guidance
        <textarea
          rows={3}
          value={draft.curator_guidance}
          disabled={locked}
          onChange={(e) => setDraft({ ...draft, curator_guidance: e.target.value })}
        />
      </label>
    </div>
  );
}

export function ScopeSwitch({
  scope, setScope, locked,
}: {
  scope: "workspace" | "global";
  setScope: (scope: "workspace" | "global") => void;
  locked: boolean;
}) {
  return (
    <div className="sy-ps-scope" role="group" aria-label="Save scope">
      <button
        type="button"
        className={scope === "workspace" ? "sy-ps-scope--on" : ""}
        data-testid="product-scope-workspace"
        disabled={locked}
        onClick={() => setScope("workspace")}
      >
        Workspace
      </button>
      <button
        type="button"
        className={scope === "global" ? "sy-ps-scope--on" : ""}
        data-testid="product-scope-global"
        disabled={locked}
        onClick={() => setScope("global")}
      >
        Global
      </button>
      <p className="sy-ps-scope-help">
        {scope === "workspace"
          ? "Saves for this workspace only. Later Global edits will not change it."
          : "Saves for every workspace on this profile, except those already set to Workspace."}
      </p>
    </div>
  );
}

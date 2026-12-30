import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import type { ProductCatalogRow, ProductView } from "../ws";
import {
  DESK_IDS, DESK_LABELS, SETTINGS_IDS, SETTINGS_LABELS, TAB_IDS, TAB_LABELS,
  definitionFrom, draftFrom, draftFromDefinition, draftsEqual, isPresetId,
  tabShown, type ProductSettingsDraft,
} from "./productSettingsModel";
import { productColor, readTheme } from "./productTheme";
import "./productSettings.css";

type Props = {
  open: boolean;
  product: ProductView;
  onClose: () => void;
  onSaved: (next: ProductView) => void;
  startCreate?: boolean;
};

type Scope = "workspace" | "global";
type SaveBody = ProductView & { warning?: string; workspaces?: string[]; error?: string };

const TEXT_MS = 400;

export default function ProductSettingsModal({
  open, product, onClose, onSaved, startCreate = false,
}: Props) {
  const [draft, setDraft] = useState<ProductSettingsDraft>(() => draftFrom(product));
  const [scope, setScope] = useState<Scope>(product.scope === "workspace" ? "workspace" : "global");
  const [globalArmed, setGlobalArmed] = useState(product.scope === "global");
  const [pendingGlobal, setPendingGlobal] = useState<"switch" | "restore" | null>(null);
  const [warnPeers, setWarnPeers] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<"idle" | "saving" | "saved">("idle");
  const [undo, setUndo] = useState<{ draft: ProductSettingsDraft; scope: Scope } | null>(null);
  const [creating, setCreating] = useState(startCreate);
  const [createName, setCreateName] = useState("");
  const [glyphPrompt, setGlyphPrompt] = useState("");
  const [createStep, setCreateStep] = useState<"name" | "glyph">("name");
  const [phoneList, setPhoneList] = useState(false);
  const [deleteAsk, setDeleteAsk] = useState(false);
  const draftRef = useRef(draft);
  const scopeRef = useRef(scope);
  const timer = useRef<number | null>(null);
  const locked = Boolean(product.locked);
  const theme = readTheme();

  draftRef.current = draft;
  scopeRef.current = scope;

  useEffect(() => {
    if (!open) return;
    setDraft(draftFrom(product));
    setScope(product.scope === "workspace" ? "workspace" : "global");
    setGlobalArmed(product.scope === "global");
    setPendingGlobal(null);
    setWarnPeers(null);
    setError(null);
    setStatus("idle");
    setUndo(null);
    setCreating(startCreate);
    setCreateName("");
    setGlyphPrompt("");
    setCreateStep("name");
    setPhoneList(false);
    setDeleteAsk(false);
  }, [open, product.id, startCreate]);

  const baseline = useMemo(
    () => draftFromDefinition(product.restore_defaults, product),
    [product],
  );
  const atDefaults = product.at_defaults ?? draftsEqual(draft, baseline);
  const restoreReason = locked
    ? "The organisation set this profile."
    : atDefaults
      ? "Already at defaults."
      : "";

  if (!open) return null;

  const persist = async (
    nextDraft: ProductSettingsDraft,
    nextScope: Scope,
    move: boolean | null,
    recordUndo: boolean,
  ) => {
    if (locked) return;
    setStatus("saving");
    setError(null);
    const resp = await fetch("/api/product/save", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        scope: nextScope,
        definition: definitionFrom(nextDraft, product),
        ...(move === null ? {} : { move_workspace_scoped: move }),
      }),
    });
    const body = await resp.json() as SaveBody;
    if (!resp.ok) {
      setError(body.error || "save failed");
      setStatus("idle");
      return;
    }
    if (body.warning === "workspace_scoped") {
      setScope("workspace");
      setGlobalArmed(false);
      setPendingGlobal("switch");
      setWarnPeers(body.workspaces ?? []);
      setStatus("idle");
      return;
    }
    if (recordUndo) {
      setUndo({
        draft: draftFrom(product),
        scope: product.scope === "workspace" ? "workspace" : "global",
      });
    }
    if (nextScope === "global") setGlobalArmed(true);
    onSaved(body);
    setDraft(draftFrom(body));
    setScope(body.scope === "workspace" ? "workspace" : "global");
    setStatus("saved");
  };

  const schedule = (next: ProductSettingsDraft, immediate: boolean) => {
    setDraft(next);
    if (locked) return;
    if (timer.current) window.clearTimeout(timer.current);
    const run = () => { void persist(next, scopeRef.current, globalArmed ? true : null, true); };
    if (immediate) run();
    else timer.current = window.setTimeout(run, TEXT_MS);
  };

  const chooseScope = (next: Scope) => {
    if (locked || next === scope) return;
    if (next === "workspace") {
      setScope("workspace");
      setGlobalArmed(false);
      setPendingGlobal(null);
      setWarnPeers(null);
      void persist(draftRef.current, "workspace", null, true);
      return;
    }
    void persist(draftRef.current, "global", null, true);
  };

  const confirmGlobal = async (yes: boolean) => {
    const action = pendingGlobal;
    setPendingGlobal(null);
    setWarnPeers(null);
    if (!yes) {
      setScope("workspace");
      setGlobalArmed(false);
      return;
    }
    setScope("global");
    setGlobalArmed(true);
    if (action === "restore") {
      await restore(true);
      return;
    }
    await persist(draftRef.current, "global", true, true);
  };

  const restore = async (move: boolean | null) => {
    if (locked || atDefaults) return;
    if (scopeRef.current === "global" && !globalArmed && (product.workspace_scoped?.length ?? 0) > 0 && move === null) {
      setPendingGlobal("restore");
      setWarnPeers(product.workspace_scoped ?? []);
      return;
    }
    setStatus("saving");
    const resp = await fetch("/api/product/restore", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        scope: scopeRef.current,
        ...(move === null ? {} : { move_workspace_scoped: move }),
      }),
    });
    const body = await resp.json() as SaveBody;
    if (!resp.ok) {
      setError(body.error || "restore failed");
      setStatus("idle");
      return;
    }
    if (body.warning === "workspace_scoped") {
      setPendingGlobal("restore");
      setWarnPeers(body.workspaces ?? []);
      setStatus("idle");
      return;
    }
    setUndo({ draft: draftFrom(product), scope });
    setDraft(draftFrom(body));
    onSaved(body);
    setStatus("saved");
  };

  const undoLast = async () => {
    if (!undo || locked) return;
    const previous = undo;
    setUndo(null);
    setDraft(previous.draft);
    setScope(previous.scope);
    await persist(previous.draft, previous.scope, previous.scope === "global" ? true : null, false);
  };

  const selectProfile = async (id: string) => {
    if (locked || id === product.id) {
      setPhoneList(false);
      return;
    }
    const resp = await fetch("/api/product/select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id }),
    });
    if (!resp.ok) {
      const body = await resp.json().catch(() => ({})) as { error?: string };
      setError(body.error || "could not switch profile");
      return;
    }
    onSaved(await resp.json() as ProductView);
    setPhoneList(false);
  };

  const finishCreate = async (glyphSvg?: string) => {
    const resp = await fetch("/api/product/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: createName.trim(), glyph_svg: glyphSvg }),
    });
    if (!resp.ok) {
      const body = await resp.json().catch(() => ({})) as { error?: string };
      setError(body.error || "could not create profile");
      return;
    }
    onSaved(await resp.json() as ProductView);
    setCreating(false);
    setPhoneList(false);
  };

  const generateGlyph = async () => {
    if (!glyphPrompt.trim()) {
      await finishCreate();
      return;
    }
    const gen = await fetch("/api/product/glyph", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ prompt: glyphPrompt.trim() }),
    });
    if (!gen.ok) {
      await finishCreate();
      return;
    }
    const body = await gen.json() as { svg?: string };
    await finishCreate(body.svg);
  };

  const deleteCustom = async () => {
    const resp = await fetch("/api/product/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: product.id }),
    });
    if (!resp.ok) {
      const body = await resp.json().catch(() => ({})) as { error?: string };
      setError(body.error || "could not delete profile");
      return;
    }
    onSaved(await resp.json() as ProductView);
    setDeleteAsk(false);
  };

  const catalog = product.catalog?.length ? product.catalog : [{
    id: product.id,
    display_name: product.display_name,
    color: product.color,
    glyph_svg: product.glyph_svg,
    preset: isPresetId(product.id),
  }];

  const setTab = (id: string, shown: boolean) => {
    const hide = new Set(draft.hide_tabs);
    if (shown) hide.delete(id);
    else hide.add(id);
    const next = {
      ...draft,
      hide_tabs: [...hide],
      graph: id === "graph" ? shown : draft.graph,
    };
    schedule(next, true);
  };

  const toggleHide = (key: "hide_desks" | "hide_settings", id: string) => {
    const have = new Set(draft[key]);
    if (have.has(id)) have.delete(id);
    else have.add(id);
    schedule({ ...draft, [key]: [...have] }, true);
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
        <header className="sy-ps-head">
          <div className="sy-ps-head-id">
            <span
              className="sy-ps-glyph"
              style={{ color: productColor(product.color, theme) }}
              dangerouslySetInnerHTML={{ __html: product.glyph_svg || "" }}
            />
            <div>
              <div id="sy-product-settings-title" className="sy-ps-title">{product.display_name}</div>
              <div className="sy-ps-kicker">{isPresetId(product.id) ? "Preset profile" : "Custom profile"}</div>
            </div>
          </div>
          <div className="sy-ps-scope" role="group" aria-label="Save scope">
            <button
              type="button"
              className={scope === "workspace" ? "sy-ps-scope--on" : ""}
              data-testid="product-scope-workspace"
              disabled={locked}
              onClick={() => chooseScope("workspace")}
            >
              Workspace
            </button>
            <button
              type="button"
              className={scope === "global" ? "sy-ps-scope--on" : ""}
              data-testid="product-scope-global"
              disabled={locked}
              onClick={() => chooseScope("global")}
            >
              Global
            </button>
            <p className="sy-ps-scope-help">
              {scope === "workspace"
                ? "Changes save for this workspace only."
                : "Changes save for every workspace on this profile, except those already set to Workspace."}
            </p>
          </div>
        </header>
        {locked && (
          <p className="sy-ps-lock" data-testid="product-lock-banner">
            The organisation set this profile. Settings cannot be changed.
          </p>
        )}
        {error && <p className="sy-ps-error">{error}</p>}
        {warnPeers && (
          <div className="sy-ps-warn" data-testid="product-global-warning">
            <p>
              Switching to Global will apply to these Workspace-scoped workspaces.
              Continue?
            </p>
            <ul>
              {warnPeers.map((path) => <li key={path}>{path}</li>)}
            </ul>
          </div>
        )}
        <div className={"sy-ps-split" + (phoneList ? " sy-ps-split--list" : "")}>
          <aside className="sy-ps-list" aria-label="Product profiles">
            <div className="sy-ps-list-label">Profiles</div>
            {catalog.map((row: ProductCatalogRow) => (
              <button
                key={row.id}
                type="button"
                className={"sy-ps-list-item" + (row.id === product.id ? " sy-ps-list-item--on" : "")}
                disabled={locked}
                onClick={() => void selectProfile(row.id)}
              >
                <span
                  className="sy-ps-glyph"
                  style={{ color: productColor(row.color, theme) }}
                  dangerouslySetInnerHTML={{ __html: row.glyph_svg || "" }}
                />
                <span>{row.display_name}</span>
                <span className="sy-ps-badge">{row.preset === false || !isPresetId(row.id) ? "Custom" : "Preset"}</span>
              </button>
            ))}
            {creating ? (
              <div className="sy-ps-create">
                {createStep === "name" ? (
                  <>
                    <input
                      data-testid="product-create-name"
                      value={createName}
                      placeholder="Profile name"
                      autoFocus
                      disabled={locked}
                      onChange={(e) => setCreateName(e.target.value)}
                    />
                    <button
                      type="button"
                      data-testid="product-create-confirm"
                      disabled={locked || !createName.trim()}
                      onClick={() => setCreateStep("glyph")}
                    >
                      Continue
                    </button>
                  </>
                ) : (
                  <>
                    <input
                      data-testid="product-create-glyph"
                      value={glyphPrompt}
                      placeholder="Describe a glyph, or leave blank"
                      disabled={locked}
                      onChange={(e) => setGlyphPrompt(e.target.value)}
                    />
                    <button type="button" data-testid="product-create-finish" onClick={() => void generateGlyph()}>
                      Create profile
                    </button>
                    <button type="button" data-testid="product-create-skip-glyph" onClick={() => void finishCreate()}>
                      Use the Workbench mark
                    </button>
                  </>
                )}
              </div>
            ) : (
              <button
                type="button"
                className="sy-ps-create-btn"
                data-testid="product-create-custom"
                disabled={locked}
                onClick={() => { setCreating(true); setCreateStep("name"); }}
              >
                New custom profile
              </button>
            )}
            <button type="button" className="sy-ps-create-btn" onClick={() => setPhoneList(false)}>
              Back to profile
            </button>
          </aside>
          <div className="sy-ps-scroll sy-ps-detail sy-product-settings-body" data-ps-scroll>
            <button
              type="button"
              className="sy-ps-phone-picker"
              data-testid="product-phone-picker"
              onClick={() => setPhoneList(true)}
            >
              <span>{product.display_name}</span>
              <span>Profiles</span>
            </button>
            <div className="sy-ps-restore-row">
              <button
                type="button"
                data-testid="product-restore-defaults"
                disabled={locked || atDefaults}
                onClick={() => void restore(globalArmed ? true : null)}
              >
                Restore defaults
              </button>
              {restoreReason && (
                <span className="sy-ps-restore-reason" data-testid="product-restore-reason">{restoreReason}</span>
              )}
              {!isPresetId(product.id) && (
                <button
                  type="button"
                  className="sy-ps-danger"
                  data-testid="product-delete-custom"
                  disabled={locked}
                  onClick={() => setDeleteAsk(true)}
                >
                  Delete
                </button>
              )}
            </div>
            {deleteAsk && (
              <div className="sy-ps-warn" data-testid="product-delete-confirm">
                <p>Delete {product.display_name}? This cannot be undone.</p>
                <button type="button" onClick={() => setDeleteAsk(false)}>Keep profile</button>
                <button type="button" data-testid="product-delete-yes" onClick={() => void deleteCustom()}>Delete</button>
              </div>
            )}
            <section className="sy-ps-section">
              <h3>Identity</h3>
              <label className="sy-ps-field">
                Display name
                <input
                  data-testid="product-display-name"
                  value={draft.display_name}
                  disabled={locked}
                  onChange={(e) => schedule({ ...draft, display_name: e.target.value }, false)}
                />
              </label>
              <div className="sy-ps-row">
                <label className="sy-ps-field">
                  Light colour
                  <span className="sy-ps-color">
                    <input
                      type="color"
                      value={draft.color_light}
                      disabled={locked}
                      onChange={(e) => schedule({ ...draft, color_light: e.target.value }, true)}
                    />
                    <input
                      value={draft.color_light}
                      disabled={locked}
                      onChange={(e) => schedule({ ...draft, color_light: e.target.value }, false)}
                    />
                  </span>
                </label>
                <label className="sy-ps-field">
                  Dark colour
                  <span className="sy-ps-color">
                    <input
                      type="color"
                      value={draft.color_dark}
                      disabled={locked}
                      onChange={(e) => schedule({ ...draft, color_dark: e.target.value }, true)}
                    />
                    <input
                      value={draft.color_dark}
                      disabled={locked}
                      onChange={(e) => schedule({ ...draft, color_dark: e.target.value }, false)}
                    />
                  </span>
                </label>
              </div>
            </section>
            <section className="sy-ps-section">
              <h3>Surfaces</h3>
              <div className="sy-ps-field">Tabs shown</div>
              <div className="sy-ps-checks">
                {TAB_IDS.map((id) => (
                  <label key={id} className="sy-ps-check">
                    <input
                      type="checkbox"
                      data-testid={id === "graph" ? "product-graph-toggle" : undefined}
                      checked={tabShown(draft, id)}
                      disabled={locked}
                      onChange={(e) => setTab(id, e.target.checked)}
                    />
                    {TAB_LABELS[id]}
                  </label>
                ))}
              </div>
              <div className="sy-ps-field" style={{ marginTop: 14 }}>Desks shown</div>
              <div className="sy-ps-checks">
                {DESK_IDS.map((id) => (
                  <label key={id} className="sy-ps-check">
                    <input
                      type="checkbox"
                      checked={!draft.hide_desks.includes(id)}
                      disabled={locked}
                      onChange={() => toggleHide("hide_desks", id)}
                    />
                    {DESK_LABELS[id]}
                  </label>
                ))}
              </div>
              <div className="sy-ps-field" style={{ marginTop: 14 }}>Settings groups shown</div>
              <div className="sy-ps-checks">
                {SETTINGS_IDS.map((id) => (
                  <label key={id} className="sy-ps-check">
                    <input
                      type="checkbox"
                      checked={!draft.hide_settings.includes(id)}
                      disabled={locked}
                      onChange={() => toggleHide("hide_settings", id)}
                    />
                    {SETTINGS_LABELS[id]}
                  </label>
                ))}
              </div>
            </section>
            <section className="sy-ps-section">
              <h3>Defaults</h3>
              <div className="sy-ps-row">
                <label className="sy-ps-field">
                  Cockpit
                  <select
                    value={draft.ui_mode}
                    disabled={locked || draft.ui_mode_lock}
                    onChange={(e) => schedule({ ...draft, ui_mode: e.target.value === "zen" ? "zen" : "power" }, true)}
                  >
                    <option value="power">Power</option>
                    <option value="zen">Zen</option>
                  </select>
                </label>
                <label className="sy-ps-field">
                  Landing tab
                  <select
                    data-testid="product-landing-tab"
                    value={draft.landing_tab}
                    disabled={locked}
                    onChange={(e) => schedule({ ...draft, landing_tab: e.target.value }, true)}
                  >
                    <option value="">Profile default</option>
                    {TAB_IDS.map((id) => <option key={id} value={id}>{TAB_LABELS[id]}</option>)}
                  </select>
                </label>
              </div>
              <label className="sy-ps-check">
                <input
                  type="checkbox"
                  checked={draft.ui_mode_lock}
                  disabled={locked}
                  onChange={(e) => schedule({ ...draft, ui_mode_lock: e.target.checked }, true)}
                />
                Lock cockpit
              </label>
              <label className="sy-ps-check">
                <input
                  type="checkbox"
                  checked={draft.sharing_emphasis}
                  disabled={locked}
                  onChange={(e) => schedule({ ...draft, sharing_emphasis: e.target.checked }, true)}
                />
                Emphasize sharing
              </label>
            </section>
            <section className="sy-ps-section">
              <h3>Wiki and ontology</h3>
              <label className="sy-ps-field">
                Wiki default
                <select
                  data-testid="product-wiki-default"
                  value={draft.wiki === null ? "unset" : draft.wiki ? "on" : "off"}
                  disabled={locked}
                  onChange={(e) => {
                    const value = e.target.value;
                    schedule({ ...draft, wiki: value === "unset" ? null : value === "on" }, true);
                  }}
                >
                  <option value="unset">Unset</option>
                  <option value="on">On</option>
                  <option value="off">Off</option>
                </select>
              </label>
              <p className="sy-ps-note">
                Choosing a profile or turning wiki on writes the default meta-ontology
                when that file is absent. Extra types get automatic graph and
                file-browser colours. An existing ontology file is left unchanged.
              </p>
              <label className="sy-ps-field">
                Curator guidance
                <textarea
                  rows={4}
                  data-testid="product-curator-guidance"
                  value={draft.curator_guidance}
                  disabled={locked}
                  onChange={(e) => schedule({ ...draft, curator_guidance: e.target.value }, false)}
                />
              </label>
            </section>
            <p className="sy-ps-status" data-testid="product-save-status">
              {status === "saving" ? "Saving…" : status === "saved" ? "Saved" : ""}
            </p>
          </div>
        </div>
        <div className="sy-ps-foot sy-confirm-actions">
          <button
            type="button"
            data-testid="product-undo"
            disabled={locked || !undo}
            onClick={() => void undoLast()}
          >
            Undo
          </button>
          <div className="sy-ps-foot-right">
            {warnPeers ? (
              <>
                <button type="button" data-testid="product-global-no" onClick={() => void confirmGlobal(false)}>No</button>
                <button type="button" className="sy-ps-primary" data-testid="product-global-yes" onClick={() => void confirmGlobal(true)}>Yes</button>
              </>
            ) : (
              <button type="button" data-testid="product-settings-close" onClick={onClose}>Close</button>
            )}
          </div>
        </div>
      </div>
    </div>,
    document.body,
  );
}

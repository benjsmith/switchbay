import { useEffect, useState, type ReactNode, type RefObject } from "react";
import { createPortal } from "react-dom";
import type { ProductCatalogRow, ProductView } from "../ws";
import ProductGlyph from "./ProductGlyph";
import {
  DefaultFields, IdentityFields, ScopeSwitch, SurfaceFields, WikiFields,
} from "./ProductSettingsFields";
import {
  DESK_LABELS, SETTINGS_LABELS, TAB_LABELS, isPresetId, shownDesks, shownSettings, shownTabs,
} from "./productSettingsModel";
import { productColor, readTheme } from "./productTheme";
import { useProductSettings } from "./useProductSettings";
import "./productSettingsLayouts.css";

type Props = {
  open: boolean;
  product: ProductView;
  onClose: () => void;
  onSaved: (next: ProductView) => void;
  layout: "split" | "grouped" | "summary";
};

function catalogOf(product: ProductView): ProductCatalogRow[] {
  if (product.catalog?.length) return product.catalog;
  return [{
    id: product.id,
    display_name: product.display_name,
    color: product.color,
    glyph_svg: product.glyph_svg,
    preset: isPresetId(product.id),
  }];
}

function Header({
  product, layoutLabel, scopeSwitch,
}: {
  product: ProductView;
  layoutLabel: string;
  scopeSwitch: ReactNode;
}) {
  const theme = readTheme();
  const color = productColor(product.color, theme);
  return (
    <header className="sy-ps-head">
      <div className="sy-ps-head-id">
        <ProductGlyph svg={product.glyph_svg} color={color} size={22} title={product.display_name} />
        <div>
          <div id="sy-product-settings-title" className="sy-ps-title">{product.display_name}</div>
          <div className="sy-ps-kicker">
            {isPresetId(product.id) ? "Preset" : "Custom"} profile
            <span className="sy-ps-preview">{layoutLabel}</span>
          </div>
        </div>
      </div>
      {scopeSwitch}
    </header>
  );
}

function Footer({
  warnPeers, busy, locked, onClose, save,
}: {
  warnPeers: string[] | null;
  busy: boolean;
  locked: boolean;
  onClose: () => void;
  save: (move: boolean | null) => Promise<void>;
}) {
  return (
    <div className="sy-ps-foot">
      {warnPeers ? (
        <>
          <button type="button" data-testid="product-global-no" onClick={() => void save(false)}>No</button>
          <button type="button" className="sy-ps-primary" data-testid="product-global-yes" onClick={() => void save(true)}>Yes</button>
        </>
      ) : (
        <>
          <button type="button" onClick={onClose}>Cancel</button>
          <button
            type="button"
            className="sy-ps-primary"
            data-testid="product-settings-save"
            disabled={busy || locked}
            onClick={() => void save(null)}
          >
            Save
          </button>
        </>
      )}
    </div>
  );
}

function Status({
  locked, error, warnPeers, warnRef,
}: {
  locked: boolean;
  error: string | null;
  warnPeers: string[] | null;
  warnRef: RefObject<HTMLDivElement>;
}) {
  return (
    <>
      {locked && (
        <p className="sy-ps-lock" data-testid="product-lock-banner">
          The organisation set this profile. Settings cannot be changed.
        </p>
      )}
      {error && <p className="sy-ps-error">{error}</p>}
      {warnPeers && (
        <div className="sy-ps-warn" data-testid="product-global-warning" ref={warnRef}>
          <p>
            Some workspaces on this profile use Workspace scope.
            Move them to the Global customization?
          </p>
          <ul>
            {warnPeers.map((path) => <li key={path}>{path}</li>)}
          </ul>
        </div>
      )}
    </>
  );
}

function ProfileList({
  product, locked, onSelect, onCreate,
}: {
  product: ProductView;
  locked: boolean;
  onSelect: (id: string) => void;
  onCreate: (name: string) => void;
}) {
  const theme = readTheme();
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const rows = catalogOf(product);
  return (
    <aside className="sy-ps-list" aria-label="Product profiles">
      <div className="sy-ps-list-label">Profiles</div>
      {rows.map((row) => (
        <button
          key={row.id}
          type="button"
          className={"sy-ps-list-item" + (row.id === product.id ? " sy-ps-list-item--on" : "")}
          disabled={locked}
          onClick={() => onSelect(row.id)}
        >
          <ProductGlyph svg={row.glyph_svg} color={productColor(row.color, theme)} size={16} />
          <span>{row.display_name}</span>
          <span className="sy-ps-badge">{row.preset === false || !isPresetId(row.id) ? "Custom" : "Preset"}</span>
        </button>
      ))}
      {creating ? (
        <form
          className="sy-ps-create"
          onSubmit={(e) => {
            e.preventDefault();
            onCreate(name);
            setCreating(false);
            setName("");
          }}
        >
          <input
            data-testid="product-create-name"
            value={name}
            placeholder="Profile name"
            autoFocus
            onChange={(e) => setName(e.target.value)}
          />
          <button type="submit" data-testid="product-create-confirm" disabled={!name.trim()}>Create</button>
        </form>
      ) : (
        <button
          type="button"
          className="sy-ps-create-btn"
          data-testid="product-create-custom"
          disabled={locked}
          onClick={() => setCreating(true)}
        >
          New custom profile
        </button>
      )}
    </aside>
  );
}

function SplitBody(props: ReturnType<typeof useProductSettings> & { product: ProductView }) {
  const { product, draft, setDraft, locked, setTabShown, toggleHide, selectProfile, createProfile } = props;
  return (
    <div className="sy-ps-split">
      <ProfileList
        product={product}
        locked={locked}
        onSelect={(id) => void selectProfile(id)}
        onCreate={(name) => void createProfile(name)}
      />
      <div className="sy-ps-scroll sy-ps-detail" data-ps-scroll>
        <section>
          <h3>Identity</h3>
          <IdentityFields draft={draft} setDraft={setDraft} locked={locked} />
        </section>
        <section>
          <h3>Surfaces</h3>
          <SurfaceFields draft={draft} locked={locked} setTabShown={setTabShown} toggleHide={toggleHide} />
        </section>
        <section>
          <h3>Defaults</h3>
          <DefaultFields draft={draft} setDraft={setDraft} locked={locked} />
        </section>
        <section>
          <h3>Wiki and ontology</h3>
          <WikiFields draft={draft} setDraft={setDraft} locked={locked} />
        </section>
      </div>
    </div>
  );
}

function GroupedBody(props: ReturnType<typeof useProductSettings>) {
  const { draft, setDraft, locked, setTabShown, toggleHide } = props;
  return (
    <div className="sy-ps-scroll" data-ps-scroll>
      <details className="sy-ps-group" open>
        <summary>Identity</summary>
        <IdentityFields draft={draft} setDraft={setDraft} locked={locked} />
      </details>
      <details className="sy-ps-group" open>
        <summary>Surfaces</summary>
        <SurfaceFields draft={draft} locked={locked} setTabShown={setTabShown} toggleHide={toggleHide} />
      </details>
      <details className="sy-ps-group" open>
        <summary>Cockpit and landing</summary>
        <DefaultFields draft={draft} setDraft={setDraft} locked={locked} />
      </details>
      <details className="sy-ps-group">
        <summary>Wiki, ontology and curator</summary>
        <WikiFields draft={draft} setDraft={setDraft} locked={locked} />
      </details>
    </div>
  );
}

function SummaryBody(props: ReturnType<typeof useProductSettings> & {
  product: ProductView;
  editing: boolean;
  setEditing: (v: boolean) => void;
}) {
  const { product, draft, setDraft, locked, setTabShown, toggleHide, editing, setEditing } = props;
  if (editing) {
    return (
      <div className="sy-ps-scroll" data-ps-scroll>
        <button type="button" className="sy-ps-back" onClick={() => setEditing(false)}>Back to summary</button>
        <section>
          <h3>Identity</h3>
          <IdentityFields draft={draft} setDraft={setDraft} locked={locked} />
        </section>
        <section>
          <h3>Surfaces</h3>
          <SurfaceFields draft={draft} locked={locked} setTabShown={setTabShown} toggleHide={toggleHide} />
        </section>
        <section>
          <h3>Defaults</h3>
          <DefaultFields draft={draft} setDraft={setDraft} locked={locked} />
        </section>
        <section>
          <h3>Wiki and ontology</h3>
          <WikiFields draft={draft} setDraft={setDraft} locked={locked} />
        </section>
      </div>
    );
  }
  const tabs = shownTabs(draft).map((id) => TAB_LABELS[id]).join(", ") || "None";
  const desks = shownDesks(draft).map((id) => DESK_LABELS[id]).join(", ") || "None";
  const groups = shownSettings(draft).map((id) => SETTINGS_LABELS[id]).join(", ") || "None";
  return (
    <div className="sy-ps-scroll sy-ps-summary" data-ps-scroll>
      <div className="sy-ps-cards">
        <article>
          <h3>Surfaces</h3>
          <p><strong>Tabs</strong> {tabs}</p>
          <p><strong>Desks</strong> {desks}</p>
          <p><strong>Settings</strong> {groups}</p>
        </article>
        <article>
          <h3>Defaults</h3>
          <p><strong>Cockpit</strong> {draft.ui_mode === "zen" ? "Zen" : "Power"}{draft.ui_mode_lock ? " · locked" : ""}</p>
          <p><strong>Landing</strong> {draft.landing_tab ? (TAB_LABELS[draft.landing_tab] ?? draft.landing_tab) : "Profile default"}</p>
          <p><strong>Wiki</strong> {draft.wiki === null ? "Unset" : draft.wiki ? "On" : "Off"}</p>
          <p><strong>Sharing</strong> {draft.sharing_emphasis ? "Emphasized" : "Normal"}</p>
        </article>
        <article>
          <h3>Identity</h3>
          <p><strong>Name</strong> {draft.display_name}</p>
          <p className="sy-ps-swatches">
            <span style={{ background: draft.color_light }} /> light {draft.color_light}
            <span style={{ background: draft.color_dark }} /> dark {draft.color_dark}
          </p>
          <p className="sy-ps-note">
            Wiki vocabulary uses the default meta-ontology unless this workspace
            already has a file. Extra types get automatic colours.
          </p>
        </article>
      </div>
      <button
        type="button"
        className="sy-ps-primary sy-ps-edit"
        data-testid="product-summary-edit"
        disabled={locked}
        onClick={() => setEditing(true)}
      >
        Edit {product.display_name}
      </button>
    </div>
  );
}

export default function ProductSettingsLayouts({ open, product, onClose, onSaved, layout }: Props) {
  const state = useProductSettings(open, product, onClose, onSaved);
  const [editing, setEditing] = useState(false);
  useEffect(() => { setEditing(false); }, [open, product.id]);
  if (!open) return null;

  const labels = {
    split: "Split preview",
    grouped: "Grouped preview",
    summary: "Summary preview",
  } as const;

  return createPortal(
    <div className="sy-confirm-backdrop sy-ps-backdrop" onClick={onClose}>
      <div
        className={`sy-confirm sy-ps-modal sy-ps-modal--${layout}`}
        role="dialog"
        aria-labelledby="sy-product-settings-title"
        data-testid="product-settings-modal"
        onClick={(e) => e.stopPropagation()}
      >
        <Header
          product={product}
          layoutLabel={labels[layout]}
          scopeSwitch={<ScopeSwitch scope={state.scope} setScope={state.setScope} locked={state.locked} />}
        />
        <Status
          locked={state.locked}
          error={state.error}
          warnPeers={state.warnPeers}
          warnRef={state.warnRef}
        />
        {layout === "split" && <SplitBody {...state} product={product} />}
        {layout === "grouped" && <GroupedBody {...state} />}
        {layout === "summary" && (
          <SummaryBody {...state} product={product} editing={editing} setEditing={setEditing} />
        )}
        <Footer
          warnPeers={state.warnPeers}
          busy={state.busy}
          locked={state.locked}
          onClose={onClose}
          save={state.save}
        />
      </div>
    </div>,
    document.body,
  );
}

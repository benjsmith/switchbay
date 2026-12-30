import { useEffect, useRef, useState } from "react";
import type { ProductCatalogRow, ProductView } from "../ws";
import Gemstone from "./Gemstone";
import { readProductSettingsLayout } from "./productSettingsLayout";
import { productColor, readTheme } from "./productTheme";
import ProductSettingsModal from "./ProductSettingsModal";
import "./productSettingsLayouts.css";

type Props = {
  product: ProductView;
  variant?: "power" | "zen";
  onChanged: (next: ProductView) => void;
};

export default function ProductChrome({ product, variant = "power", onChanged }: Props) {
  const [open, setOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [theme, setTheme] = useState(readTheme);
  const wrapRef = useRef<HTMLDivElement>(null);
  const color = productColor(product.color, theme);
  const layoutPreview = readProductSettingsLayout() !== "current";

  useEffect(() => {
    const obs = new MutationObserver(() => setTheme(readTheme()));
    obs.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => obs.disconnect();
  }, []);

  useEffect(() => {
    if (!open) return;
    const onDoc = (ev: MouseEvent) => {
      if (!wrapRef.current?.contains(ev.target as Node)) setOpen(false);
    };
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDoc);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const toggle = () => setOpen((cur) => !cur);

  const choose = async (id: string) => {
    if (product.locked) return;
    const resp = await fetch("/api/product/select", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id }),
    });
    if (!resp.ok) return;
    onChanged(await resp.json() as ProductView);
    setOpen(false);
  };

  const create = async () => {
    if (product.locked) return;
    const name = window.prompt("Name this profile");
    if (!name || !name.trim()) return;
    let glyphSvg: string | undefined;
    const draw = window.prompt("Describe a glyph, or leave blank for the Workbench mark");
    if (draw && draw.trim()) {
      const gen = await fetch("/api/product/glyph", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ prompt: draw.trim() }),
      });
      if (gen.ok) {
        const body = await gen.json() as { svg?: string };
        if (body.svg && window.confirm("Use this generated glyph?")) glyphSvg = body.svg;
      }
    }
    const resp = await fetch("/api/product/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: name.trim(), glyph_svg: glyphSvg }),
    });
    if (!resp.ok) return;
    onChanged(await resp.json() as ProductView);
    setOpen(false);
  };

  const catalog = product.catalog ?? [];

  return (
    <div
      className={"sy-product-chrome" + (variant === "zen" ? " sy-product-chrome--zen" : "")}
      ref={wrapRef}
    >
      {layoutPreview ? (
        <button
          type="button"
          className="sy-product-glyph-btn"
          style={{ color }}
          title={`${product.display_name} profile`}
          aria-label={`${product.display_name} profile`}
          aria-haspopup="listbox"
          data-testid="product-gemstone"
          onClick={toggle}
        >
          <span
            aria-hidden="true"
            dangerouslySetInnerHTML={{ __html: product.glyph_svg || "" }}
          />
        </button>
      ) : (
        <Gemstone
          svg={product.glyph_svg}
          color={color}
          title={`${product.display_name} profile`}
          onClick={toggle}
        />
      )}
      <button
        type="button"
        className="sy-product-brand"
        data-testid="product-brand"
        onClick={toggle}
      >
        <span className="sy-product-switchbay">switchbay</span>
        <span className="sy-product-sep"> | </span>
        <span className="sy-product-name" style={{ color }}>{product.display_name}</span>
      </button>
      {open && (
        <div className="sy-product-menu" role="listbox" aria-label="Product profiles" data-testid="product-dropdown">
          {product.locked && (
            <div className="sy-product-locked">The organisation set this profile.</div>
          )}
          {catalog.map((row: ProductCatalogRow) => (
            <button
              key={row.id}
              type="button"
              role="option"
              aria-selected={row.id === product.id}
              className={"sy-product-item" + (row.id === product.id ? " sy-product-item--sel" : "")}
              disabled={Boolean(product.locked)}
              onClick={() => void choose(row.id)}
            >
              <span
                className="sy-product-item-glyph"
                style={{ color: productColor(row.color, theme) }}
                dangerouslySetInnerHTML={{ __html: row.glyph_svg || "" }}
              />
              <span style={{ color: productColor(row.color, theme) }}>{row.display_name}</span>
            </button>
          ))}
          <div className="sy-product-menu-foot">
            <button
              type="button"
              className="sy-product-foot-btn"
              data-testid="product-settings"
              onClick={() => { setOpen(false); setSettingsOpen(true); }}
            >
              Settings
            </button>
            <button
              type="button"
              className="sy-product-foot-btn"
              data-testid="product-add"
              disabled={Boolean(product.locked)}
              onClick={() => void create()}
            >
              +
            </button>
          </div>
        </div>
      )}
      <ProductSettingsModal
        open={settingsOpen}
        product={product}
        onClose={() => setSettingsOpen(false)}
        onSaved={onChanged}
      />
    </div>
  );
}

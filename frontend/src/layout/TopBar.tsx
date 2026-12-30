import { useEffect, useRef, useState } from "react";
import HelpButton from "./HelpButton";
import PasteboardButton from "./PasteboardButton";
import RunningTasksButton from "./RunningTasksButton";
import SettingsButton from "./SettingsButton";
import WorkspaceSwitcher from "./WorkspaceSwitcher";
import ProductChrome from "../product/ProductChrome";
import useNarrow from "./useNarrow";
import type { ProductView, Workspaces } from "../ws";

type Props = {
  workspaces: Workspaces;
  modeName: string;
  hydrating?: boolean;
  product: ProductView;
  onProduct: (next: ProductView) => void;
  onOpenSettings: () => void;
  onOpenHelp: () => void;
};

export default function TopBar({
  workspaces, modeName, hydrating = false, product, onProduct, onOpenSettings, onOpenHelp,
}: Props) {
  const narrow = useNarrow();
  const [moreOpen, setMoreOpen] = useState(false);
  const moreRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!narrow) setMoreOpen(false);
  }, [narrow]);

  useEffect(() => {
    if (!moreOpen) return;
    const onDoc = (ev: MouseEvent) => {
      if (!moreRef.current?.contains(ev.target as Node)) setMoreOpen(false);
    };
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") setMoreOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDoc);
      document.removeEventListener("keydown", onKey);
    };
  }, [moreOpen]);

  return (
    <>
      <ProductChrome product={product} onChanged={onProduct} />
      <WorkspaceSwitcher workspaces={workspaces} modeName={modeName} hydrating={hydrating} />
      <span className="sy-spacer" />
      {narrow ? (
        <div className="sy-topbar-more" ref={moreRef}>
          <button
            type="button"
            className="sy-icon-btn sy-topbar-more-btn"
            aria-label="More"
            title="More"
            aria-expanded={moreOpen}
            aria-haspopup="menu"
            onClick={() => setMoreOpen((v) => !v)}
          >
            <svg viewBox="0 0 16 16" width="16" height="16" fill="currentColor" aria-hidden="true">
              <circle cx="3.5" cy="8" r="1.4" />
              <circle cx="8" cy="8" r="1.4" />
              <circle cx="12.5" cy="8" r="1.4" />
            </svg>
          </button>
          {moreOpen && (
            <div className="sy-topbar-more-menu" role="menu" aria-label="More actions">
              <RunningTasksButton />
              <PasteboardButton />
              <HelpButton onClick={() => { setMoreOpen(false); onOpenHelp(); }} />
            </div>
          )}
        </div>
      ) : (
        <>
          <RunningTasksButton />
          <PasteboardButton />
          <HelpButton onClick={onOpenHelp} />
        </>
      )}
      <SettingsButton onClick={onOpenSettings} />
    </>
  );
}

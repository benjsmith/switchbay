import { useCallback, useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import MobilePaneNav from "./MobilePaneNav";
import useNarrow from "./useNarrow";

type Props = {
  topbar: ReactNode;
  sidebar: ReactNode;
  center: ReactNode;
  rail: ReactNode;
};

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * Three-column shell with a top bar. Grid layout defined in index.css.
 *
 * At narrow widths the Browser column leaves the grid and becomes a
 * drawer that a top-bar button opens. The centre tabs and the chat rail
 * share one pane, switched from a bottom bar, so each gets the full
 * phone width. The button and the bottom bar only render there, so the
 * desktop layout is the same markup as before apart from the hidden
 * drawer header.
 */
export default function Shell({ topbar, sidebar, center, rail }: Props) {
  const narrow = useNarrow();
  const [open, setOpen] = useState(false);
  const [pane, setPane] = useState<"tabs" | "chat">("tabs");
  const toggleRef = useRef<HTMLButtonElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const sideRef = useRef<HTMLElement>(null);
  const wasOpen = useRef(false);

  const drawerOpen = narrow && open;

  // The drawer is meaningless on a wide window: a rotation or resize
  // past the breakpoint closes it so it does not reopen later.
  useEffect(() => {
    if (!narrow) {
      setOpen(false);
      setPane("tabs");
    }
  }, [narrow]);

  // Focus moves into the drawer on open and back to the toggle on close.
  useEffect(() => {
    if (drawerOpen) {
      closeRef.current?.focus();
    } else if (wasOpen.current) {
      toggleRef.current?.focus();
    }
    wasOpen.current = drawerOpen;
  }, [drawerOpen]);

  const close = useCallback(() => setOpen(false), []);

  const onDrawerKeyDown = useCallback((e: KeyboardEvent<HTMLElement>) => {
    if (!drawerOpen) return;
    if (e.key === "Escape" && !e.defaultPrevented) {
      e.preventDefault();
      e.stopPropagation();
      close();
      return;
    }
    if (e.key !== "Tab") return;
    // Keep Tab inside the drawer while it is open.
    const root = sideRef.current;
    if (!root) return;
    const items = Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
      (el) => el.offsetParent !== null || el === document.activeElement,
    );
    if (items.length === 0) return;
    const first = items[0];
    const last = items[items.length - 1];
    const active = document.activeElement;
    if (e.shiftKey && (active === first || !root.contains(active))) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && (active === last || !root.contains(active))) {
      e.preventDefault();
      first.focus();
    }
  }, [drawerOpen, close]);

  // Escape also closes the drawer when focus has landed outside it
  // (for example after a click on the page behind).
  useEffect(() => {
    if (!drawerOpen) return;
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented) close();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [drawerOpen, close]);

  return (
    <div className={"sy-shell" + (narrow ? ` sy-shell--pane-${pane}` : "")}>
      <header className="sy-topbar">
        {narrow && (
          <button
            ref={toggleRef}
            type="button"
            className="sy-icon-btn sy-side-toggle"
            aria-label="Browser sidebar"
            title="Browser sidebar"
            aria-expanded={drawerOpen}
            aria-controls="sy-side"
            onClick={() => setOpen((v) => !v)}
          >
            <svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <rect x="2" y="3" width="12" height="10" rx="1.5" />
              <line x1="6" y1="3" x2="6" y2="13" />
            </svg>
          </button>
        )}
        {topbar}
      </header>
      {drawerOpen && <div className="sy-side-backdrop" onClick={close} aria-hidden="true" />}
      <aside
        id="sy-side"
        ref={sideRef}
        className={"sy-side" + (drawerOpen ? " sy-side--open" : "")}
        aria-label="Browser"
        onKeyDown={onDrawerKeyDown}
        {...(narrow ? { role: "dialog", "aria-modal": drawerOpen || undefined } : {})}
      >
        <div className="sy-side-drawer-head">
          <button
            ref={closeRef}
            type="button"
            className="sy-icon-btn"
            aria-label="Close sidebar"
            title="Close"
            onClick={close}
          >
            <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" aria-hidden="true">
              <line x1="3.5" y1="3.5" x2="12.5" y2="12.5" />
              <line x1="12.5" y1="3.5" x2="3.5" y2="12.5" />
            </svg>
          </button>
        </div>
        {sidebar}
      </aside>
      <section className="sy-center">{center}</section>
      <aside className="sy-rail">{rail}</aside>
      {narrow && (
        <MobilePaneNav
          label="Workbench panes"
          active={pane}
          onSelect={(id) => setPane(id === "chat" ? "chat" : "tabs")}
          items={[
            { id: "tabs", label: "Tabs" },
            { id: "chat", label: "Chat" },
          ]}
        />
      )}
    </div>
  );
}

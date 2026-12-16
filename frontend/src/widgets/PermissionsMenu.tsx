import { useEffect, useRef, useState } from "react";
import ActModeToggles from "./ActModeToggles";
import WebPolicyToggle from "./WebPolicyToggle";

/** One header control for Web, browser use, and computer use.

The rail is already full beside the model picker. Three switches in
that row, or a second row under it, crowd the header and take height
from the thread. This menu keeps a single button on the row. The
switches open over the thread and do not change its height.
*/
export default function PermissionsMenu() {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLSpanElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDoc = (ev: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(ev.target as Node)) setOpen(false);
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

  const openList = () => {
    setOpen(false);
    window.dispatchEvent(new CustomEvent("sy:open-settings", {
      detail: { section: "permissions" },
    }));
  };

  return (
    <span className="sy-perm-menu" ref={wrapRef}>
      <button
        type="button"
        className={"sy-perm-menu-btn" + (open ? " sy-perm-menu-btn--open" : "")}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label="Permissions"
        title="Web, browser use, and computer use for this workspace"
        onClick={() => setOpen((v) => !v)}
      >
        Permissions
      </button>
      {open && (
        <div className="sy-perm-menu-panel" role="dialog" aria-label="Permissions">
          <WebPolicyToggle />
          <ActModeToggles />
          <button type="button" className="sy-perm-menu-link" onClick={openList}>
            Permissions in this workspace
          </button>
        </div>
      )}
    </span>
  );
}

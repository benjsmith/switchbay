import { useEffect, useState } from "react";
import type { GraphData } from "../lib/graphTypes";
import FileBrowser from "./FileBrowser";
import SourceBrowser from "./SourceBrowser";
import { useIngestDrop } from "./ingestDrop";
import ThemeToggle from "../layout/ThemeToggle";
import ModeToggle from "../layout/ModeToggle";
import CeSidebarSlot from "../widgets/embed/CeSidebarSlot";
import { useCeGraph } from "../widgets/embed/useProxiedSkillEmbeds";

type Props = {
  data: GraphData | null;
  error: string | null;
  /** Counter bumped by App on `files_changed` WS broadcasts. Folded
   *  into FileBrowser's refreshKey so an agent's Write or fileops
   *  delete shows up without a manual refresh. */
  filesVersion: number;
  uiModeLocked?: boolean;
};

/** The bottom pane's Files|Sources segmented toggle (D1). */
function BottomSeg({
  view, onChange,
}: {
  view: "files" | "sources";
  onChange: (v: "files" | "sources") => void;
}) {
  return (
    <div className="sy-side-seg" role="tablist" aria-label="Bottom pane view">
      <button
        type="button"
        role="tab"
        aria-selected={view === "files"}
        className={"sy-side-seg-btn" + (view === "files" ? " sy-side-seg-btn--on" : "")}
        onClick={() => onChange("files")}
        title="The workspace's on-disk file tree"
      >
        Files
      </button>
      <button
        type="button"
        role="tab"
        aria-selected={view === "sources"}
        className={"sy-side-seg-btn" + (view === "sources" ? " sy-side-seg-btn--on" : "")}
        onClick={() => onChange("sources")}
        title="Where this wiki's pages came from — external files and links the curator extracted"
      >
        Sources
      </button>
    </div>
  );
}

/**
 * Switch Bay Browser (Power mode). Stacks two views vertically inside
 * the left column:
 *   - top: Curiosity Engine's own page sidebar (Pages|Files, search,
 *     `+` upload), mounted through /embed/ce and shared with the Graph
 *     canvas — the wiki stays always in view. Only shown when CE is
 *     installed and the workspace has a wiki.
 *   - bottom: the lower-level browse surface — Files|Sources toggle
 *     (D1) between the on-disk file tree (OS-style ops) and the
 *     provenance tree over external `extracted_from` paths.
 * The whole column is a drop target (D5): dropping files or folders
 * stages them into the vault and dispatches background ingest agents
 * — the `+` button instead opens the upload dialog (vault/raw/,
 * ingest optional).
 *
 * Zen mode shows the same three browsers side by side instead — see
 * ZenBrowserTab, which composes the same parts.
 */
export default function Sidebar({ error, filesVersion, uiModeLocked = false }: Props) {
  const ce = useCeGraph();
  const showWiki = !!ce?.installed && ce.hasWiki;
  // Bottom-pane mode (D1): the wiki page list stays always-visible on
  // top; the BOTTOM pane is the lower-level browse surface and flips
  // between the on-disk file tree and the external-sources
  // provenance tree.
  const [view, setView] = useState<"files" | "sources">("files");
  const showSources = showWiki;
  const { uploading, dragOver, dropProps } = useIngestDrop();
  useEffect(() => {
    const onReveal = () => setView("files");
    window.addEventListener("sy:reveal-file", onReveal);
    return () => window.removeEventListener("sy:reveal-file", onReveal);
  }, []);

  // Do not tear the CE session down here. Power ↔ Zen unmounts this
  // sidebar while Zen still needs the same wiki viewer; resetting on
  // that toggle dropped the embed host lock, reloaded a large
  // data.json, and collapsed the shell. App resets the session on
  // workspace change (Sidebar is also keyed by workspace).

  return (
    // display:contents — the wrapper adds DnD without touching the
    // column's flex layout; events bubble up from the panes.
    <div style={{ display: "contents" }} {...dropProps}>
      <div className="sy-side-head" data-tour="browser">
        <span>BROWSER</span>
        {uploading && (
          <span
            className="sy-side-uploading"
            title="Ingest agent running — click to open Agents"
          >
            ⟳ {uploading}
          </span>
        )}
      </div>
      {ce === null ? (
        <div className="sy-side-pages">
          <p className="sy-ce-sidebar-slot-status">Loading browser…</p>
        </div>
      ) : showWiki ? (
        // CE's page list (Pages|Files) persists across Graph/Agents/Editor;
        // the Graph tab mounts the canvas from the same embed session.
        <div className="sy-side-pages sy-side-pages--ce-embed">
          <CeSidebarSlot />
        </div>
      ) : null}
      {error && showWiki && (
        <div className="sy-side-body" style={{ color: "var(--type-fact)" }}>
          {error}
        </div>
      )}
      <div className={"sy-side-files" + (showWiki ? "" : " sy-side-files--full")}>
        {view === "files" || !showSources ? (
          <FileBrowser
            refreshKey={filesVersion}
            headExtra={
              showSources ? <BottomSeg view={view} onChange={setView} /> : undefined
            }
          />
        ) : (
          <SourceBrowser
            refreshKey={filesVersion}
            headExtra={
              <BottomSeg view={view} onChange={setView} />
            }
          />
        )}
      </div>
      <footer className="sy-side-bottom">
        <ThemeToggle />
        <ModeToggle locked={uiModeLocked} />
      </footer>
      {dragOver && (
        <div className="sy-side-dropveil" aria-hidden="true">
          <div className="sy-side-dropveil-inner">
            Drop to ingest — files (or a folder) are staged into the
            vault and background agents extract wiki pages.
          </div>
        </div>
      )}
    </div>
  );
}

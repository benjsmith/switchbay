import { useCallback, useEffect, useState } from "react";
import type { TabContext } from "./tabRegistry";
import type { CustomTabTarget, CustomTabTargetStatus } from "../ws";
import {
  isHtmlPath,
  isUnboundOrBroken,
  mapFileLoadResponse,
  type FileTabLoadState,
  type PreviewServer,
} from "./customTabTarget";
import UnboundTargetPanel from "./UnboundTargetPanel";
import LivePreviewTab from "../widgets/preview/LivePreviewTab";
import { previewCustomTabBinding } from "../lib/livePreview";

type CustomTabRow = {
  id: string;
  title?: string;
  target?: CustomTabTarget;
  target_status?: CustomTabTargetStatus;
};

export default function CustomTab({ tab }: TabContext) {
  const [status, setStatus] = useState<CustomTabTargetStatus | null>(
    tab.target_status ?? null,
  );
  const [previewServers, setPreviewServers] = useState<PreviewServer[]>([]);
  const [fileLoad, setFileLoad] = useState<FileTabLoadState>({ kind: "loading" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const r = await fetch(`/api/tabs/custom?id=${encodeURIComponent(tab.id)}`);
      if (!r.ok) {
        setStatus(tab.target_status ?? {
          state: tab.target ? "broken" : "unbound",
          reason: tab.target ? undefined : "No target bound",
        });
        return;
      }
      const body = (await r.json()) as {
        tabs?: CustomTabRow[];
        preview_servers?: PreviewServer[];
      };
      const row = (body.tabs ?? []).find((t) => t.id === tab.id);
      setPreviewServers(Array.isArray(body.preview_servers) ? body.preview_servers : []);
      setStatus(row?.target_status ?? tab.target_status ?? null);
    } catch {
      setStatus(tab.target_status ?? null);
    }
  }, [tab.id, tab.target, tab.target_status]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const target = status?.target ?? tab.target;
  const unbound = isUnboundOrBroken({ ...tab, target }, status);

  const loadFile = useCallback(async (path: string, cancelled: () => boolean) => {
    setFileLoad({ kind: "loading" });
    try {
      const r = await fetch(`/api/file?path=${encodeURIComponent(path)}`);
      let body: unknown = null;
      try {
        body = await r.json();
      } catch {
        body = null;
      }
      if (cancelled()) return;
      const next = mapFileLoadResponse(path, r.status, body);
      if (next.kind === "broken") {
        setStatus({
          state: "broken",
          reason: next.reason,
          target: { type: "file", path },
        });
      }
      setFileLoad(next);
      if (next.kind === "syncing") {
        void fetch("/api/file/hydrate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path, kind: "file" }),
        }).catch(() => { /* syncing pane already explains the wait */ });
      }
    } catch {
      if (!cancelled()) {
        setFileLoad({
          kind: "unavailable",
          reason: `Could not load \`${path}\``,
        });
      }
    }
  }, []);

  useEffect(() => {
    if (unbound || !target || target.type !== "file") {
      setFileLoad({ kind: "loading" });
      return;
    }
    let cancelled = false;
    void loadFile(target.path, () => cancelled);
    return () => { cancelled = true; };
  }, [unbound, target, loadFile]);

  const onBind = async (next: CustomTabTarget) => {
    setBusy(true);
    setError(null);
    try {
      const r = await fetch("/api/tabs/custom/bind", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ tab_id: tab.id, target: next }),
      });
      const body = (await r.json()) as { error?: string; target_status?: CustomTabTargetStatus };
      if (!r.ok) {
        setError(body.error || "Could not bind this tab.");
        return;
      }
      if (body.target_status) setStatus(body.target_status);
      await refresh();
    } catch {
      setError("Could not bind this tab.");
    } finally {
      setBusy(false);
    }
  };

  const onRemove = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await fetch("/api/tabs/custom/remove", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ tab_id: tab.id }),
      });
      if (!r.ok) {
        const body = (await r.json()) as { error?: string };
        setError(body.error || "Could not remove this tab.");
      }
    } catch {
      setError("Could not remove this tab.");
    } finally {
      setBusy(false);
    }
  };

  const recoveryPanel = (heading?: string, reason?: string) => (
    <UnboundTargetPanel
      tab={tab}
      status={status}
      previewServers={previewServers}
      busy={busy}
      error={error}
      onBind={onBind}
      onRemove={onRemove}
      heading={heading}
      reason={reason}
    />
  );

  if (unbound || fileLoad.kind === "broken") {
    return recoveryPanel(
      (status?.state === "broken" || fileLoad.kind === "broken")
        ? "Broken target"
        : "Unbound target",
      fileLoad.kind === "broken" ? fileLoad.reason : undefined,
    );
  }

  if (target?.type === "file") {
    if (fileLoad.kind === "loading") {
      return <div className="sy-placeholder"><p>Loading {target.path}…</p></div>;
    }
    if (fileLoad.kind === "syncing") {
      const from = fileLoad.service ? ` from ${fileLoad.service}` : "";
      return (
        <div className="sy-unbound-panel">
          <h2>{tab.title}</h2>
          <p className="sy-unbound-kicker">Syncing</p>
          <p>
            Downloading <code>{target.path}</code>{from}…
          </p>
          <div className="sy-unbound-actions">
            <button
              type="button"
              disabled={busy}
              onClick={() => { void loadFile(target.path, () => false); }}
            >
              Retry
            </button>
            <button
              type="button"
              className="sy-unbound-remove"
              disabled={busy}
              onClick={() => { void onRemove(); }}
            >
              Remove tab
            </button>
          </div>
        </div>
      );
    }
    if (fileLoad.kind === "unavailable") {
      return recoveryPanel("Cannot preview file", fileLoad.reason);
    }
    if (fileLoad.kind === "image") {
      return (
        <div className="sy-custom-image-wrap">
          <img className="sy-custom-image" src={fileLoad.src} alt={target.path} />
        </div>
      );
    }
    if (fileLoad.kind === "text") {
      if (isHtmlPath(target.path)) {
        // srcDoc keeps an opaque origin (sandbox without allow-same-origin).
        // Relative assets beside the HTML file will not load until the
        // Live Preview origin lands.
        return (
          <iframe
            className="sy-custom-frame"
            title={tab.title}
            sandbox="allow-scripts"
            srcDoc={fileLoad.text}
          />
        );
      }
      return (
        <pre className="sy-custom-file">{fileLoad.text}</pre>
      );
    }
  }

  if (target?.type === "report") {
    const src = `/api/report-packages/${encodeURIComponent(target.slug)}/`;
    return (
      <iframe
        className="sy-custom-frame"
        title={tab.title}
        sandbox="allow-scripts"
        src={src}
      />
    );
  }

  if (target?.type === "preview") {
    const binding = previewCustomTabBinding(target.server, previewServers);
    if (!binding.bound) {
      return recoveryPanel("Broken target", binding.reason ?? undefined);
    }
    return <LivePreviewTab serverId={target.server} />;
  }

  return recoveryPanel();
}

import { useCallback, useEffect, useState } from "react";
import type { TabContext } from "./tabRegistry";
import type { CustomTabTarget, CustomTabTargetStatus } from "../ws";
import { isHtmlPath, isUnboundOrBroken, type PreviewServer } from "./customTabTarget";
import UnboundTargetPanel from "./UnboundTargetPanel";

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
  const [fileText, setFileText] = useState<string | null>(null);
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

  useEffect(() => {
    if (unbound || !target || target.type !== "file") {
      setFileText(null);
      return;
    }
    let cancelled = false;
    void (async () => {
      try {
        const r = await fetch(`/api/file?path=${encodeURIComponent(target.path)}`);
        if (!r.ok) {
          if (!cancelled) setFileText(null);
          return;
        }
        const body = (await r.json()) as { text?: string };
        if (!cancelled) setFileText(typeof body.text === "string" ? body.text : "");
      } catch {
        if (!cancelled) setFileText(null);
      }
    })();
    return () => { cancelled = true; };
  }, [unbound, target]);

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

  if (unbound) {
    return (
      <UnboundTargetPanel
        tab={tab}
        status={status}
        previewServers={previewServers}
        busy={busy}
        error={error}
        onBind={onBind}
        onRemove={onRemove}
      />
    );
  }

  if (target?.type === "file") {
    if (fileText === null) {
      return <div className="sy-placeholder"><p>Loading {target.path}…</p></div>;
    }
    if (isHtmlPath(target.path)) {
      return (
        <iframe
          className="sy-custom-frame"
          title={tab.title}
          sandbox="allow-scripts"
          srcDoc={fileText}
        />
      );
    }
    return (
      <pre className="sy-custom-file">{fileText}</pre>
    );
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
    return (
      <div className="sy-unbound-panel">
        <h2>{tab.title}</h2>
        <p>
          Bound to preview server <code>{target.server}</code>.
        </p>
        <p className="sy-unbound-note">
          Live Preview will host this server once the preview origin is available.
        </p>
      </div>
    );
  }

  return (
    <UnboundTargetPanel
      tab={tab}
      status={status}
      previewServers={previewServers}
      busy={busy}
      error={error}
      onBind={onBind}
      onRemove={onRemove}
    />
  );
}

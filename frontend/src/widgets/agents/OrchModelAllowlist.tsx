import { useCallback, useEffect, useRef, useState } from "react";
import {
  allowlistSaveHint,
  applyOptimisticDeselect,
  applyOptimisticToggle,
  controlsLocked,
  deniedModelsScope,
  deniedScopeHint,
  isCurrentRequest,
  nextAllowlistScope,
  rollbackToggle,
  scopeToggleView,
  type DeniedModelsScope,
} from "./orchAllowlistScope";

export type OrchModelRow = {
  key: string;
  provider: string;
  provider_label: string;
  model: string;
  category: string;
  local: boolean;
  allowed: boolean;
  strength: number;
};

function groupRank(pid: string, rows: OrchModelRow[]): number {
  if (pid === "github_copilot") return 0;
  const cat = rows[0]?.category || "";
  if (cat === "subscription") return 1;
  if (rows[0]?.local) return 3;
  return 2;
}

export default function OrchModelAllowlist(props: {
  refreshTick?: number;
  heading?: string;
  showScopeToggle?: boolean;
}) {
  const refreshTick = props.refreshTick ?? 0;
  const heading = props.heading ?? "Auto-mode models";
  const showScopeToggle = props.showScopeToggle ?? false;
  const [rows, setRows] = useState<OrchModelRow[] | null>(null);
  const [scope, setScope] = useState<DeniedModelsScope>("global");
  const [saving, setSaving] = useState(false);
  const [hint, setHint] = useState<string | null>(null);
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const requestSeq = useRef(0);
  const locked = controlsLocked(saving);
  const toggleView = scopeToggleView(scope);

  const applyBody = (body: { models?: OrchModelRow[]; scope?: unknown }) => {
    if (Array.isArray(body.models)) setRows(body.models);
    if (body.scope !== undefined) setScope(deniedModelsScope(body.scope));
  };

  const load = useCallback(async () => {
    const seq = ++requestSeq.current;
    try {
      const r = await fetch("/api/orchestration/models");
      if (!isCurrentRequest(seq, requestSeq.current)) return;
      if (r.ok) {
        const body = await r.json() as { models?: OrchModelRow[]; scope?: unknown };
        if (!isCurrentRequest(seq, requestSeq.current)) return;
        setRows(Array.isArray(body.models) ? body.models : []);
        setScope(deniedModelsScope(body.scope));
        setHint(null);
        return;
      }
      if (r.status === 404) {
        setHint(
          "This UI needs a current daemon. Run make refresh BUILD=1 "
          + "(restart alone does not rebuild the dashboard).",
        );
      } else {
        setHint("Could not load Auto-mode models.");
      }
      setRows([]);
    } catch {
      if (!isCurrentRequest(seq, requestSeq.current)) return;
      setRows([]);
      setHint(
        "Could not reach the daemon. Run make refresh BUILD=1.",
      );
    }
  }, []);

  useEffect(() => { void load(); }, [load, refreshTick]);

  const post = useCallback(async (payload: Record<string, unknown>) => {
    const r = await fetch("/api/orchestration/models", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!r.ok) {
      await load();
      setHint(allowlistSaveHint(r.status));
      return false;
    }
    requestSeq.current += 1;
    applyBody(await r.json() as { models?: OrchModelRow[]; scope?: unknown });
    setHint(null);
    return true;
  }, [load]);

  const setAllowlistScope = useCallback(async (clicked: DeniedModelsScope) => {
    const next = nextAllowlistScope(scope, clicked, saving);
    if (next === null) return;
    setSaving(true);
    setScope(next);
    try {
      const ok = await post({ scope: next });
      if (!ok) setScope(scope);
    } catch {
      setScope(scope);
      await load();
      setHint(allowlistSaveHint(null));
    } finally {
      setSaving(false);
    }
  }, [load, post, saving, scope]);

  const deselectProvider = useCallback(async (pid: string) => {
    if (saving) return;
    setSaving(true);
    setRows((cur) => applyOptimisticDeselect(cur ?? [], pid));
    try {
      const ok = await post({ provider: pid, allowed: false });
      if (!ok) await load();
    } catch {
      await load();
      setHint(allowlistSaveHint(null));
    } finally {
      setSaving(false);
    }
  }, [load, post, saving]);

  const toggle = useCallback(async (key: string, allowed: boolean) => {
    if (saving) return;
    setSaving(true);
    setRows((cur) => applyOptimisticToggle(cur ?? [], key, allowed));
    try {
      const ok = await post({ key, allowed });
      if (!ok) {
        setRows((cur) => rollbackToggle(cur ?? [], key, !allowed));
      }
    } catch {
      setRows((cur) => rollbackToggle(cur ?? [], key, !allowed));
      setHint(allowlistSaveHint(null));
    } finally {
      setSaving(false);
    }
  }, [post, saving]);

  const groups = new Map<string, OrchModelRow[]>();
  for (const row of rows ?? []) {
    const list = groups.get(row.provider) ?? [];
    list.push(row);
    groups.set(row.provider, list);
  }

  return (
    <div className="sy-orch-models">
      <div className="sy-orch-models-head">
        <h4>{heading}</h4>
        {showScopeToggle && (
          <span
            className="sy-orch-models-scope"
            role="group"
            aria-label="Allowlist scope"
            title={toggleView.tooltip}
          >
            <button
              type="button"
              className={"sy-settings-pill" + (toggleView.globalPressed ? " sy-settings-pill--on" : "")}
              aria-pressed={toggleView.globalPressed}
              disabled={locked}
              title={toggleView.tooltip}
              onClick={() => void setAllowlistScope("global")}
            >
              Global
            </button>
            <button
              type="button"
              className={"sy-settings-pill" + (toggleView.localPressed ? " sy-settings-pill--on" : "")}
              aria-pressed={toggleView.localPressed}
              disabled={locked}
              title={toggleView.tooltip}
              onClick={() => void setAllowlistScope("local")}
            >
              Local
            </button>
          </span>
        )}
      </div>
      <p className="sy-orch-models-hint">
        {deniedScopeHint(scope)} Non-local
        catalogs are preferred when available; the effort slider buys
        quality — a kernel check on simple wiki answers, fan-out and
        stronger models on hard work. Local stays a fallback.
      </p>
      {hint && <p className="sy-orch-models-hint">{hint}</p>}
      {rows === null && (
        <p className="sy-orch-models-hint">Loading available models…</p>
      )}
      {rows !== null && rows.length === 0 && !hint && (
        <p className="sy-orch-models-hint">
          No keyed models yet. Sign in to Copilot or start a local
          server, then Refresh.
        </p>
      )}
      {groups.size > 0 && (
        <div className="sy-orch-models-groups">
          {[...groups.entries()]
            .sort((a, b) => groupRank(a[0], a[1]) - groupRank(b[0], b[1]))
            .map(([pid, list], i) => {
              const expanded = open[pid] ?? (i < 2 || pid === "github_copilot");
              const nOn = list.filter((r) => r.allowed).length;
              return (
                <fieldset key={pid} className="sy-orch-models-group">
                  <legend>
                    <span className="sy-orch-models-legend">
                      <button
                        type="button"
                        className="sy-orch-models-toggle"
                        aria-expanded={expanded}
                        onClick={() => setOpen((s) => ({ ...s, [pid]: !expanded }))}
                      >
                        {expanded ? "▾" : "▸"} {list[0]?.provider_label || pid}
                        {list[0]?.local ? " · local" : list[0]?.category ? ` · ${list[0].category}` : ""}
                        <span className="sy-orch-models-count">
                          {nOn}/{list.length}
                        </span>
                      </button>
                      {nOn > 0 && (
                        <button
                          type="button"
                          className="sy-orch-models-none"
                          disabled={locked}
                          onClick={() => void deselectProvider(pid)}
                          title={`Uncheck every ${list[0]?.provider_label || pid} model`}
                        >
                          Deselect all
                        </button>
                      )}
                    </span>
                  </legend>
                  {expanded && (
                    <div className="sy-orch-models-list">
                      {list.map((row) => (
                        <label key={row.key} className="sy-orch-models-item">
                          <input
                            type="checkbox"
                            checked={row.allowed}
                            disabled={locked}
                            onChange={(e) => void toggle(row.key, e.target.checked)}
                          />
                          <code>{row.model}</code>
                          {row.local && <span className="sy-orch-models-local">local</span>}
                        </label>
                      ))}
                    </div>
                  )}
                </fieldset>
              );
            })}
        </div>
      )}
    </div>
  );
}

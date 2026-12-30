import { useEffect, useMemo, useRef, useState } from "react";
import type { ProductView } from "../ws";
import {
  definitionFrom,
  draftFrom,
  type ProductSettingsDraft,
} from "./productSettingsModel";

export function useProductSettings(
  open: boolean,
  product: ProductView,
  onClose: () => void,
  onSaved: (next: ProductView) => void,
) {
  const [draft, setDraft] = useState<ProductSettingsDraft>(() => draftFrom(product));
  const [scope, setScope] = useState<"workspace" | "global">(
    product.scope === "workspace" ? "workspace" : "global",
  );
  const [warnPeers, setWarnPeers] = useState<string[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const warnRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (warnPeers) warnRef.current?.scrollIntoView({ block: "nearest" });
  }, [warnPeers]);

  useEffect(() => {
    if (!open) return;
    setDraft(draftFrom(product));
    setScope(product.scope === "workspace" ? "workspace" : "global");
    setWarnPeers(null);
    setError(null);
  }, [open, product]);

  const definition = useMemo(() => definitionFrom(draft, product), [draft, product]);
  const locked = Boolean(product.locked);

  const toggleHide = (key: "hide_tabs" | "hide_desks" | "hide_settings", id: string) => {
    setDraft((cur) => {
      const have = new Set(cur[key]);
      if (have.has(id)) have.delete(id);
      else have.add(id);
      return { ...cur, [key]: [...have] };
    });
  };

  const setTabShown = (id: string, shown: boolean) => {
    setDraft((cur) => {
      const hide = new Set(cur.hide_tabs);
      if (shown) hide.delete(id);
      else hide.add(id);
      if (id === "graph") {
        return { ...cur, graph: shown, hide_tabs: [...hide] };
      }
      return { ...cur, hide_tabs: [...hide] };
    });
  };

  const save = async (move: boolean | null) => {
    if (locked) return;
    setBusy(true);
    setError(null);
    try {
      const resp = await fetch("/api/product/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          scope,
          definition,
          ...(move === null ? {} : { move_workspace_scoped: move }),
        }),
      });
      const body = await resp.json() as ProductView & { warning?: string; workspaces?: string[]; error?: string };
      if (!resp.ok) {
        setError(body.error || "save failed");
        return;
      }
      if (body.warning === "workspace_scoped") {
        setWarnPeers(body.workspaces ?? []);
        return;
      }
      onSaved(body);
      onClose();
    } finally {
      setBusy(false);
    }
  };

  const selectProfile = async (id: string) => {
    if (locked || id === product.id) return;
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
  };

  const createProfile = async (name: string) => {
    if (locked) return;
    const trimmed = name.trim();
    if (!trimmed) return;
    const resp = await fetch("/api/product/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: trimmed }),
    });
    if (!resp.ok) {
      const body = await resp.json().catch(() => ({})) as { error?: string };
      setError(body.error || "could not create profile");
      return;
    }
    onSaved(await resp.json() as ProductView);
  };

  return {
    draft, setDraft, scope, setScope, warnPeers, setWarnPeers, busy, error,
    warnRef, locked, toggleHide, setTabShown, save, selectProfile, createProfile,
  };
}

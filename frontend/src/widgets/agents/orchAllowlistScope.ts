/** Auto-mode allowlist scope: global by default, optional workspace override. */

export type DeniedModelsScope = "global" | "local";

export type AllowlistRow = {
  key: string;
  provider: string;
  allowed: boolean;
};

export const DENIED_SCOPE_TOOLTIP =
  "Global: this allowlist applies to every workspace. "
  + "Local: this workspace keeps its own list and does not change the others.";

export function deniedModelsScope(raw: unknown): DeniedModelsScope {
  return raw === "local" ? "local" : "global";
}

export function deniedScopeHint(scope: DeniedModelsScope): string {
  if (scope === "local") {
    return "Auto may use checked models in this workspace only.";
  }
  return "Auto may use checked models in every workspace.";
}

export function scopeToggleView(scope: DeniedModelsScope): {
  globalPressed: boolean;
  localPressed: boolean;
  tooltip: string;
} {
  return {
    globalPressed: scope === "global",
    localPressed: scope === "local",
    tooltip: DENIED_SCOPE_TOOLTIP,
  };
}

/** Next scope after a toggle click. Null means leave the current scope. */
export function nextAllowlistScope(
  current: DeniedModelsScope,
  clicked: DeniedModelsScope,
  saving: boolean,
): DeniedModelsScope | null {
  if (saving || clicked === current) return null;
  return clicked;
}

export function applyOptimisticToggle<T extends AllowlistRow>(
  rows: T[],
  key: string,
  allowed: boolean,
): T[] {
  return rows.map((row) => (row.key === key ? { ...row, allowed } : row));
}

export function rollbackToggle<T extends AllowlistRow>(
  rows: T[],
  key: string,
  allowed: boolean,
): T[] {
  return applyOptimisticToggle(rows, key, allowed);
}

export function applyOptimisticDeselect<T extends AllowlistRow>(
  rows: T[],
  provider: string,
): T[] {
  const othersOn = rows.filter((row) => row.provider !== provider && row.allowed);
  const keep = othersOn.length === 0
    ? rows.find((row) => row.provider === provider && row.allowed)
    : undefined;
  return rows.map((row) => (
    row.provider !== provider || row.key === keep?.key
      ? row
      : { ...row, allowed: false }
  ));
}

export function allowlistSaveHint(status: number | null): string {
  if (status === 404) {
    return "Saving the allowlist needs a current daemon. Run make refresh BUILD=1.";
  }
  return "Could not save the allowlist.";
}

export function isCurrentRequest(seq: number, latest: number): boolean {
  return seq === latest;
}

export function controlsLocked(saving: boolean): boolean {
  return saving;
}

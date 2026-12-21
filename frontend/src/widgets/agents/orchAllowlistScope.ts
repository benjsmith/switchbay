/** Auto-mode allowlist scope: global by default, optional workspace override. */

export type DeniedModelsScope = "global" | "local";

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

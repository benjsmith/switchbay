import type { UiMode } from "../layout/ModeToggle";

/** Power is refused while the product profile locks the cockpit. */
export function walkthroughMode(
  requested: UiMode,
  locked: boolean,
  current: UiMode,
): UiMode {
  if (locked && requested === "power") return current === "zen" ? "zen" : "zen";
  return requested;
}

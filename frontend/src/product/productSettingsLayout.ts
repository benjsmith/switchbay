export type ProductSettingsLayout = "current" | "split" | "grouped" | "summary";

/** Throwaway design-preview flag. Default stays the shipped modal. */
export function readProductSettingsLayout(): ProductSettingsLayout {
  if (typeof window === "undefined") return "current";
  const q = new URLSearchParams(window.location.search).get("psLayout");
  if (q === "split" || q === "grouped" || q === "summary") return q;
  return "current";
}

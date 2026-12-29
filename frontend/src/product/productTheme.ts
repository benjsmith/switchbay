import type { ProductColor, ProductView } from "../ws";

export const FULL_PRODUCT: ProductView = {
  id: "full",
  display_name: "Workbench",
  color: { light: "#2f9874", dark: "#6be8b3" },
  defaults: { ui_mode: "power", ui_mode_lock: false, graph: true },
  graph: true,
};

export function productColor(color: ProductColor | undefined, theme: string): string {
  const pair = color ?? FULL_PRODUCT.color;
  return theme === "light" ? pair.light : pair.dark;
}

export function readTheme(): string {
  return document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
}

export function graphAllowed(product: ProductView | null | undefined, ceInstalled: boolean): boolean {
  if (!ceInstalled) return false;
  if (product && product.graph === false) return false;
  if (product?.defaults?.graph === false) return false;
  return true;
}

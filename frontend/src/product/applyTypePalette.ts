type ThemePalette = Record<string, string>;

function asMap(raw: unknown): ThemePalette {
  if (!raw || typeof raw !== "object") return {};
  const out: ThemePalette = {};
  for (const [key, value] of Object.entries(raw as Record<string, unknown>)) {
    if (typeof value === "string" && /^#[0-9a-fA-F]{6}$/.test(value.trim())) {
      out[key] = value.trim();
    }
  }
  return out;
}

export function themePaletteOf(data: unknown, theme: string): ThemePalette {
  if (!data || typeof data !== "object") return {};
  const rec = data as {
    palette?: unknown;
    paletteLight?: unknown;
    paletteDark?: unknown;
  };
  const themed = theme === "light" ? asMap(rec.paletteLight) : asMap(rec.paletteDark);
  const fallback = asMap(rec.palette);
  return Object.keys(themed).length ? { ...fallback, ...themed } : fallback;
}

export function applyTypePalette(data: unknown, theme: string): void {
  if (!data || typeof data !== "object") return;
  const rec = data as { palette?: unknown };
  const chosen = themePaletteOf(data, theme);
  // Classic graph, the legend, and the sidebar read data.palette.
  // Keep that map on the theme colours so a custom type does not
  // stay on the single fallback swatch.
  if (!rec.palette || typeof rec.palette !== "object") rec.palette = {};
  Object.assign(rec.palette as Record<string, string>, chosen);
  const root = document.documentElement;
  for (const [typeName, hex] of Object.entries(chosen)) {
    const safe = typeName.replace(/[^a-zA-Z0-9_-]/g, "");
    if (!safe) continue;
    root.style.setProperty(`--type-${safe}`, hex);
  }
}

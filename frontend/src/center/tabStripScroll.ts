/** Keep Graph visible when Overview is the active tab. */

export function nextTabStripScrollLeft(opts: {
  activeId: string | null | undefined;
  activeKind?: string | null;
  scrollLeft: number;
}): number {
  const id = String(opts.activeId || "");
  const kind = String(opts.activeKind || "");
  if (id === "overview" || kind === "overview") return 0;
  return opts.scrollLeft;
}

export function pinTabStripForActiveTab(
  el: { scrollLeft: number } | null | undefined,
  opts: {
    activeId: string | null | undefined;
    activeKind?: string | null;
  },
): number {
  if (!el) return 0;
  const next = nextTabStripScrollLeft({
    activeId: opts.activeId,
    activeKind: opts.activeKind,
    scrollLeft: el.scrollLeft,
  });
  if (el.scrollLeft !== next) el.scrollLeft = next;
  return el.scrollLeft;
}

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

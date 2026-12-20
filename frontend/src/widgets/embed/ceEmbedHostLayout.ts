/**
 * Keep Switch Bay's document from inheriting Curiosity Engine wiki-view
 * layout. CE's main.css is linked into this document and sets
 * `body { display: flex }`. The host lock (`sy-embed-hosting`) forces
 * `display: block` so #root stays viewport-wide.
 *
 * If that lock drops while the stylesheet is still linked — Power
 * sidebar unmount on a Zen toggle, a wiki rebuild that reloads
 * data.json, CE restart — #root shrinks to its content width. Zen
 * then splits a too-narrow shell (not 50/50 of the window) and Power
 * parks the rail left of a blank right zone.
 */

export const CE_EMBED_HOST_CLASS = "sy-embed-hosting";
export const CE_EMBED_CSS_ATTR = "data-sy-ce-embed-css";

export function lockCeEmbedHost(doc: Document = document): void {
  try {
    doc.documentElement.dataset.syHost = "1";
  } catch {
    /* ignore */
  }
  try {
    doc.body.classList.add(CE_EMBED_HOST_CLASS);
  } catch {
    /* ignore */
  }
}

export function ceEmbedStylesheetPresent(doc: Document = document): boolean {
  try {
    return !!doc.querySelector(`link[${CE_EMBED_CSS_ATTR}]`);
  } catch {
    return false;
  }
}

/**
 * Drop the host lock only when CE's stylesheet is gone. Leaving the
 * class on is harmless (`display: block`); dropping it while CE CSS
 * remains is what collapses the shell.
 */
export function releaseCeEmbedHost(doc: Document = document): void {
  if (ceEmbedStylesheetPresent(doc)) {
    lockCeEmbedHost(doc);
    return;
  }
  try {
    doc.body.classList.remove(CE_EMBED_HOST_CLASS, "hosted");
  } catch {
    /* ignore */
  }
}

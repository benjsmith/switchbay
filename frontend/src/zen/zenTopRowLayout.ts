import { useLayoutEffect, type RefObject } from "react";

/**
 * Zen top-row layout.
 *
 * In Zen the workspace switcher (the brand button), the graph's corner
 * buttons and Curiosity Engine's wiki search are separate absolutely
 * positioned elements. The search is centred in the graph pane, so on
 * anything but a very wide graph pane it slides under the switcher, and
 * on narrow windows the switcher runs past the right edge.
 *
 * This measures the pieces and publishes their geometry as CSS custom
 * properties on the Zen root; index.css places the switcher and the
 * search from those values:
 *   --sy-zen-ws-left / --sy-zen-ws-top / --sy-zen-ws-max
 *       switcher position and the width it may use before truncating
 *   --sy-zen-search-left / --sy-zen-search-width / --sy-zen-search-top
 *       search position and width, in graph-pane coordinates
 * The search shares the top row while a usable width is left between
 * the switcher and the graph's physics button; otherwise it drops to a
 * second row under the switcher, inside the graph pane.
 */

const EDGE = 12; // pane edge inset, matches CE's search offset
const GAP = 8;
const ROW_GAP = 6;
const SEARCH_MAX = 420; // CE's own search width
const SEARCH_MIN = 120; // below this the search drops to its own row
const SWITCHER_MIN = 96; // room kept for the switcher on narrow windows
const TOP = 16;
const SEARCH_TOP = 14;

type Box = { left: number; right: number; top: number; bottom: number; width: number; height: number };

function box(el: Element | null): Box | null {
  if (!el) return null;
  const r = el.getBoundingClientRect();
  return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height };
}

function shown(el: Element | null): el is HTMLElement {
  if (!(el instanceof HTMLElement)) return false;
  const cs = getComputedStyle(el);
  return cs.display !== "none" && cs.visibility !== "hidden";
}

function belowRoom(leftBox: DOMRect, paneVisible: boolean, rowRight: number): number {
  const wsLeft = leftBox.left + EDGE;
  const limit = paneVisible && leftBox.right - EDGE - wsLeft >= SWITCHER_MIN
    ? Math.min(rowRight, leftBox.right - EDGE)
    : rowRight;
  return limit - wsLeft;
}

export function layoutZenTopRow(root: HTMLElement): void {
  const left = root.querySelector<HTMLElement>(".sy-zen-left");
  const cluster = root.querySelector<HTMLElement>(".sy-zen-left-cluster");
  const ws = cluster ?? root.querySelector<HTMLElement>(".sy-ws-wrap--zen");
  if (!ws) return;
  if (!left && !cluster) return;
  const rootBox = root.getBoundingClientRect();
  const leftBox = (left ?? root).getBoundingClientRect();
  const viewportRight = Math.min(rootBox.right, document.documentElement.clientWidth || rootBox.right);

  // Right limit for the top row: before the floating chrome cluster.
  const chrome = root.querySelector<HTMLElement>(":scope > .sy-zen-chrome--top");
  const chromeBox = shown(chrome) ? box(chrome) : null;
  const rowRight = Math.min(viewportRight, chromeBox ? chromeBox.left : viewportRight) - EDGE;

  // Natural width: lift any earlier cap and the label truncation so a
  // widening window lets the switcher grow back.
  const btn = ws.querySelector<HTMLElement>(".sy-zen-brand-btn");
  const prevMax = ws.style.maxWidth;
  const prevBtnMax = btn ? btn.style.maxWidth : "";
  ws.style.maxWidth = "none";
  if (btn) btn.style.maxWidth = "none";
  const labels = ws.querySelectorAll<HTMLElement>(".sy-zen-brand, .sy-zen-wsname, .sy-product-name");
  labels.forEach((el) => { el.style.overflow = "visible"; });
  const natural = Math.ceil(Math.max(ws.getBoundingClientRect().width, btn ? btn.getBoundingClientRect().width : 0));
  labels.forEach((el) => { el.style.overflow = ""; });
  ws.style.maxWidth = prevMax;
  if (btn) btn.style.maxWidth = prevBtnMax;

  // The graph pane's own top-right controls (physics settings) bound
  // the switcher when the pane is wide enough to hold them.
  const paneEl = left?.querySelector<HTMLElement>(".graph-search")?.parentElement ?? null;
  const gear = paneEl?.querySelector(".settings-trigger") ?? null;
  const gearBox = shown(gear) ? gear.getBoundingClientRect() : null;
  const paneVisible = leftBox.width > 0;

  // Corner buttons (replay, split, add) sit at the top-left of the graph.
  let cornerRight = leftBox.left + EDGE;
  let cornerBottom = leftBox.top + TOP;
  let cornersShown = false;
  for (const sel of [".sy-graph-replay-btn", ".sy-graph-split-btn", ".sy-graph-add-btn"]) {
    const el = left?.querySelector(sel) ?? null;
    if (!shown(el)) continue;
    cornersShown = true;
    const b = el.getBoundingClientRect();
    cornerRight = Math.max(cornerRight, b.right);
    cornerBottom = Math.max(cornerBottom, b.bottom);
  }

  // Switcher beside the corner buttons, kept inside the graph pane; when
  // that leaves too little room it takes its own row beneath them. Only
  // when the graph pane is collapsed away may it use the window width.
  let wsLeft: number;
  let wsTop: number;
  let wsMax: number;
  const beside = cornerRight + GAP;
  let besideLimit = rowRight;
  if (paneVisible) {
    besideLimit = Math.min(rowRight, leftBox.right - EDGE);
    if (gearBox && gearBox.left - GAP > beside + SWITCHER_MIN) {
      besideLimit = Math.min(besideLimit, gearBox.left - GAP);
    }
  }
  const roomBeside = besideLimit - beside;
  const fitsBeside = cornersShown
    ? roomBeside >= Math.min(natural, SWITCHER_MIN)
    : rowRight - (leftBox.left + EDGE) >= SWITCHER_MIN;
  if (!cornersShown) {
    wsLeft = leftBox.left + EDGE;
    wsTop = TOP;
    wsMax = rowRight - wsLeft;
  } else if (fitsBeside && !(roomBeside < natural && belowRoom(leftBox, paneVisible, rowRight) > roomBeside)) {
    // Beside the corner buttons, unless the full label only fits on the
    // row below them inside the graph pane.
    wsLeft = beside;
    wsTop = TOP;
    wsMax = roomBeside;
  } else {
    wsLeft = leftBox.left + EDGE;
    wsTop = cornerBottom - leftBox.top + ROW_GAP;
    wsMax = belowRoom(leftBox, paneVisible, rowRight);
  }
  wsMax = Math.max(0, wsMax);
  const wsWidth = Math.min(natural, wsMax);
  const wsRight = wsLeft + wsWidth;
  const wsHeight = ws.getBoundingClientRect().height || 28;

  root.style.setProperty("--sy-zen-ws-left", wsLeft - rootBox.left + "px");
  root.style.setProperty("--sy-zen-ws-top", wsTop + "px");
  root.style.setProperty("--sy-zen-ws-max", wsMax + "px");

  const search = left?.querySelector<HTMLElement>(".graph-search") ?? null;
  const pane = search?.parentElement ?? null;
  if (!search || !pane || leftBox.width <= 0) return;
  const paneBox = pane.getBoundingClientRect();

  // Physics settings button at the graph pane's top-right.
  const searchGear = pane.querySelector(".settings-trigger");
  const searchGearBox = shown(searchGear) ? box(searchGear) : null;
  const paneRight = Math.min(paneBox.right, leftBox.right);
  const searchRightLimit = (searchGearBox ? Math.min(paneRight, searchGearBox.left) : paneRight) - GAP;

  const wsBottom = leftBox.top + wsTop + wsHeight;
  const switcherOnTopRow = wsTop === TOP && cornersShown;
  const besideLeft = Math.max(paneBox.left + EDGE, rootBox.left + wsRight + GAP);
  const avail = searchRightLimit - besideLeft;

  let sLeft: number;
  let sWidth: number;
  let sTop: number;
  if (switcherOnTopRow && avail >= SEARCH_MIN) {
    sWidth = Math.min(SEARCH_MAX, avail);
    // Stay centred in the pane when the centred position clears the
    // switcher; otherwise sit in the free space right of it.
    const centred = paneBox.left + (paneBox.width - sWidth) / 2;
    sLeft = Math.min(Math.max(centred, besideLeft), searchRightLimit - sWidth);
    sTop = SEARCH_TOP;
  } else {
    const rowLeft = paneBox.left + EDGE;
    const rowRightLimit = paneRight - EDGE;
    sWidth = Math.max(0, Math.min(SEARCH_MAX, rowRightLimit - rowLeft));
    sLeft = rowLeft + Math.max(0, (rowRightLimit - rowLeft - sWidth) / 2);
    sTop = Math.max(wsBottom, cornerBottom) - paneBox.top + ROW_GAP;
  }
  root.style.setProperty("--sy-zen-search-left", sLeft - paneBox.left + "px");
  root.style.setProperty("--sy-zen-search-width", sWidth + "px");
  root.style.setProperty("--sy-zen-search-top", sTop + "px");
}

export default function useZenTopRowLayout(rootRef: RefObject<HTMLDivElement | null>): void {
  useLayoutEffect(() => {
    const root = rootRef.current;
    if (!root) return;
    let frame = 0;
    const observed = new Set<Element>();
    const ro = new ResizeObserver(() => schedule());
    const watch = (el: Element | null) => {
      if (el && !observed.has(el)) {
        observed.add(el);
        ro.observe(el);
      }
    };
    const run = () => {
      frame = 0;
      watch(root.querySelector(".sy-zen-left"));
      watch(root.querySelector(".sy-zen-left-cluster"));
      watch(root.querySelector(".sy-ws-wrap--zen"));
      watch(root.querySelector(".sy-ws-wrap--zen .sy-zen-brand-btn"));
      watch(root.querySelector(":scope > .sy-zen-chrome--top"));
      watch(root.querySelector(".sy-zen-left .graph-search"));
      layoutZenTopRow(root);
    };
    function schedule() {
      if (!frame) frame = requestAnimationFrame(run);
    }
    const mo = new MutationObserver(schedule);
    mo.observe(root, { childList: true, subtree: true, characterData: true });
    window.addEventListener("resize", schedule);
    ro.observe(root);
    run();
    return () => {
      if (frame) cancelAnimationFrame(frame);
      ro.disconnect();
      mo.disconnect();
      window.removeEventListener("resize", schedule);
    };
  }, [rootRef]);
}

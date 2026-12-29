/** Classic graph viewBox stays 0×0 when the SVG is measured while hidden. */

export function graphBoxReady(width: number, height: number): boolean {
  return Number.isFinite(width) && Number.isFinite(height) && width >= 2 && height >= 2;
}

export function remeasureClassicGraph(root: ParentNode | null): boolean {
  if (!root) return false;
  const svg = root.querySelector("#graph svg");
  if (!(svg instanceof SVGElement)) return false;
  const box = svg.getBoundingClientRect();
  if (!graphBoxReady(box.width, box.height)) return false;
  window.dispatchEvent(new Event("resize"));
  return true;
}

type AtlasHost = {
  getBoundingClientRect: () => { width: number; height: number };
  querySelector: (selector: string) => unknown;
};

type AtlasViewer = {
  fitToContent?: (opts?: { maxScale?: number }) => void;
};

/** Fit Atlas once the canvas is mounted and the host box has a size. */
export function fitAtlasIfReady(host: AtlasHost | null, viewer: AtlasViewer | undefined): boolean {
  if (!host || !viewer?.fitToContent) return false;
  if (!host.querySelector("#graph")) return false;
  const box = host.getBoundingClientRect();
  if (!graphBoxReady(box.width, box.height)) return false;
  viewer.fitToContent({ maxScale: 1.2 });
  return true;
}

/** Classic graph viewBox stays 0×0 when the SVG is measured while hidden. */

export function graphBoxReady(width: number, height: number): boolean {
  return Number.isFinite(width) && Number.isFinite(height) && width >= 2 && height >= 2;
}

export function classicViewBox(width: number, height: number): string | null {
  if (!graphBoxReady(width, height)) return null;
  return `${-width / 2},${-height / 2},${width},${height}`;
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

/**
 * Zen top row geometry against the isolated mocked backend (E2E_MOCK=1).
 *
 * The workspace switcher (Zen brand button) and Curiosity Engine's wiki
 * search (".graph-search", placeholder "Search wiki…") must never
 * overlap, and neither may be clipped by the window, at any viewport
 * width from 320 to 2560 px, at several heights and graph-pane splits.
 * The same sweep opens the Graph tab in Power mode and checks the
 * top-bar switcher against the wiki search there.
 *
 * The mock serves a stub CE stylesheet, so the spec supplies CE's own
 * .graph-search placement rules (absolute, centred in the graph pane).
 */
import { test, expect, type Page } from "@playwright/test";
import { spawn, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { captureMock, mockExited, mockReport } from "./mockLog";

const MOCK_WS = "/tmp/switchbay-e2e-mock-ws";
const PORT = process.env.E2E_ZEN_TOP_PORT || "41770";
const BASE = process.env.E2E_BASE_URL || `http://127.0.0.1:${PORT}`;

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "../../..");
const dist = path.join(repo, "frontend/dist");

// Curiosity Engine wiki-view main.css, graph search placement.
const CE_SEARCH_CSS = `
#graph-pane { flex: 1; position: relative; overflow: hidden; }
.graph-search {
  position: absolute;
  top: 14px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 10;
  display: flex;
  align-items: center;
  gap: 6px;
  width: min(420px, calc(100% - 120px));
  padding: 4px 8px 4px 12px;
  border: 1px solid #888;
  border-radius: 999px;
  box-sizing: border-box;
}
#graph-search-input { flex: 1 1 auto; min-width: 0; font-size: 13px; }
.settings-trigger { position: absolute; top: 12px; right: 14px; z-index: 12; padding: 6px; }
`;

let mockProc: ChildProcess | null = null;
let startedHere = false;

async function waitHealth(url: string, timeoutMs = 20_000): Promise<void> {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    if (mockExited()) break;
    try {
      const r = await fetch(`${url}/api/health`);
      if (r.ok) {
        const body = await r.json();
        if (body.e2e_mock === true && body.workspace === MOCK_WS) return;
        throw new Error("refusing non-fixture backend");
      }
    } catch {
      /* not up yet */
    }
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error(`mock backend did not become healthy at ${url}\n${mockReport()}`);
}

async function setCe(mode: "absent" | "stub"): Promise<void> {
  const r = await fetch(`${BASE}/api/e2e/ce`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode, graph_tab: true }),
  });
  expect(r.ok).toBe(true);
}

test.beforeAll(async () => {
  if (!fs.existsSync(path.join(dist, "index.html"))) {
    throw new Error("frontend/dist missing — build before Playwright");
  }
  let healthy = false;
  try {
    const r = await fetch(`${BASE}/api/health`);
    if (r.ok) {
      const body = (await r.json()) as { workspace?: string; e2e_mock?: boolean };
      healthy = Boolean(body.e2e_mock && body.workspace === MOCK_WS);
    }
  } catch {
    /* start our own */
  }
  if (!healthy) {
    mockProc = spawn(
      "uv",
      ["run", "--no-sync", "python", path.join(here, "mock_backend.py"),
        "--host", "127.0.0.1", "--port", PORT, "--dist", dist],
      { cwd: repo, env: { ...process.env, PYTHONPATH: path.join(repo, "src") }, stdio: "pipe" },
    );
    captureMock(mockProc);
    startedHere = true;
    await waitHealth(BASE);
  }
  await setCe("stub");
});

test.afterAll(async () => {
  if (startedHere && mockProc && mockProc.pid) mockProc.kill("SIGTERM");
});

test.setTimeout(240_000);

type Rect = { left: number; top: number; right: number; bottom: number; width: number; height: number };

function widths(): number[] {
  const set = new Set<number>([320, 2560]);
  for (let w = 320; w <= 2560; w += 37) set.add(w);
  for (const w of [360, 375, 390, 414, 480, 600, 768, 820, 1024, 1280, 1366, 1440, 1536, 1920, 2048]) set.add(w);
  return [...set].sort((a, b) => a - b);
}

const HEIGHTS = [560, 720, 800, 1080, 1440];
const SPLITS = [50, 20, 35, 65, 85];

async function open(page: Page, mode: "zen" | "power", split: number): Promise<void> {
  await page.route("**/embed/ce/static/main.css", (route) =>
    route.fulfill({ contentType: "text/css", body: CE_SEARCH_CSS }),
  );
  await page.addInitScript(([m, s]) => {
    localStorage.setItem("sy:ui-mode", m as string);
    localStorage.setItem("sy:zen-split", String(s));
    try { navigator.serviceWorker?.getRegistrations?.().then((rs) => rs.forEach((r) => r.unregister())); } catch { /* ignore */ }
  }, [mode, split] as const);
  const resp = await page.goto(BASE + "/", { waitUntil: "domcontentloaded" });
  expect(resp?.ok()).toBe(true);
  await page.locator(mode === "zen" ? ".sy-zen" : ".sy-shell").waitFor({ timeout: 15_000 });
  const health = await page.evaluate(async () => (await fetch("/api/health")).json());
  expect(health.e2e_mock, "backend must be the labeled mock").toBe(true);
  if (mode === "power") {
    await page.getByRole("tab", { name: "Graph" }).click();
  }
  await page.locator(".graph-search").first().waitFor({ state: "attached", timeout: 15_000 });
  await page.locator(".sy-ws-wrap").first().waitFor({ state: "attached", timeout: 15_000 });
}

/**
 * Visible rectangle of an element: its border box clipped by every
 * ancestor that hides overflow. Null when nothing of it is visible.
 */
async function visibleRect(page: Page, selector: string): Promise<Rect | null> {
  return page.evaluate((sel) => {
    const el = document.querySelector(sel);
    if (!el) return null;
    const r = el.getBoundingClientRect();
    let left = r.left, top = r.top, right = r.right, bottom = r.bottom;
    for (let p = el.parentElement; p; p = p.parentElement) {
      const cs = getComputedStyle(p);
      if (cs.display === "none" || cs.visibility === "hidden") return null;
      const pr = p.getBoundingClientRect();
      if (cs.overflowX !== "visible") { left = Math.max(left, pr.left); right = Math.min(right, pr.right); }
      if (cs.overflowY !== "visible") { top = Math.max(top, pr.top); bottom = Math.min(bottom, pr.bottom); }
    }
    const cs = getComputedStyle(el);
    if (cs.display === "none" || cs.visibility === "hidden") return null;
    if (right - left <= 0.5 || bottom - top <= 0.5) return null;
    return { left, top, right, bottom, width: right - left, height: bottom - top };
  }, selector);
}

async function borderRect(page: Page, selector: string): Promise<Rect | null> {
  return page.evaluate((sel) => {
    const el = document.querySelector(sel);
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height };
  }, selector);
}

function intersects(a: Rect, b: Rect): boolean {
  return a.left < b.right - 0.5 && b.left < a.right - 0.5 && a.top < b.bottom - 0.5 && b.top < a.bottom - 0.5;
}

async function settle(page: Page): Promise<void> {
  await page.evaluate(() => new Promise<void>((resolve) => {
    requestAnimationFrame(() => requestAnimationFrame(() => resolve()));
  }));
  await page.waitForTimeout(60);
}

async function checkPair(page: Page, tag: string, vw: number, vh: number, problems: string[]): Promise<void> {
  const ws = await visibleRect(page, ".sy-ws-wrap");
  const search = await visibleRect(page, ".graph-search");
  const wsBox = await borderRect(page, ".sy-ws-wrap");
  if (!ws || !wsBox) {
    problems.push(`${tag}: workspace switcher not visible`);
    return;
  }
  // The switcher is never inside a clipping pane, so its border box must
  // be fully inside the window.
  if (!tag.startsWith("power") && (wsBox.left < -0.5 || wsBox.right > vw + 0.5 || wsBox.top < -0.5 || wsBox.bottom > vh + 0.5)) {
    problems.push(`${tag}: switcher outside window ${JSON.stringify(wsBox)}`);
  }
  if (search && intersects(ws, search)) {
    problems.push(`${tag}: switcher ${JSON.stringify(ws)} overlaps search ${JSON.stringify(search)}`);
  }
  if (tag.startsWith("power")) {
    // Power: the search sits in the centre column under the top bar. At
    // narrow widths that column (and the search with it) is squeezed out
    // by the fixed rail, so only judge the search while it is shown.
    if (search && (search.left < -0.5 || search.right > vw + 0.5)) {
      problems.push(`${tag}: search outside window ${JSON.stringify(search)}`);
    }
    return;
  }
  // Zen: while the graph pane is open the search must be fully visible.
  const paneOpen = await page.evaluate(() => {
    const left = document.querySelector(".sy-zen-left");
    return !!left && left.getBoundingClientRect().width > 0;
  });
  if (!paneOpen) return;
  const searchBox = await borderRect(page, ".graph-search");
  if (!search || !searchBox) {
    problems.push(`${tag}: wiki search not visible while the graph pane is open`);
    return;
  }
  if (searchBox.left < -0.5 || searchBox.right > vw + 0.5 || searchBox.top < -0.5 || searchBox.bottom > vh + 0.5) {
    problems.push(`${tag}: search outside window ${JSON.stringify(searchBox)}`);
  }
  if (Math.abs(search.width - searchBox.width) > 0.5 || Math.abs(search.height - searchBox.height) > 0.5) {
    problems.push(`${tag}: search clipped ${JSON.stringify(searchBox)} visible ${JSON.stringify(search)}`);
  }
}

test("zen workspace switcher and wiki search never overlap or leave the window, 320-2560 px", async ({ page }) => {
  const problems: string[] = [];
  const ws = widths();
  let checks = 0;
  await page.setViewportSize({ width: 1400, height: 900 });
  await open(page, "zen", 50);
  for (let si = 0; si < SPLITS.length; si++) {
    const split = SPLITS[si];
    await page.evaluate((s) => localStorage.setItem("sy:zen-split", String(s)), split);
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.locator(".sy-zen").waitFor({ timeout: 15_000 });
    await page.locator(".graph-search").first().waitFor({ state: "attached", timeout: 15_000 });
    for (let wi = 0; wi < ws.length; wi++) {
      const width = ws[wi];
      const height = HEIGHTS[(wi + si) % HEIGHTS.length];
      await page.setViewportSize({ width, height });
      await settle(page);
      await checkPair(page, `zen split ${split} ${width}x${height}`, width, height, problems);
      checks++;
    }
    // Sweep back down as well: growing then shrinking must land on the
    // same layout, so a stale measurement cannot hide an overlap.
    for (let wi = ws.length - 1; wi >= 0; wi -= 3) {
      const width = ws[wi];
      const height = HEIGHTS[(wi + si + 2) % HEIGHTS.length];
      await page.setViewportSize({ width, height });
      await settle(page);
      await checkPair(page, `zen split ${split} shrink ${width}x${height}`, width, height, problems);
      checks++;
    }
  }
  expect(checks).toBeGreaterThanOrEqual(ws.length * SPLITS.length);
  expect(problems, problems.join("\n")).toEqual([]);
});

test("power top bar keeps the workspace switcher apart from the wiki search, 320-2560 px", async ({ page }) => {
  const problems: string[] = [];
  await page.setViewportSize({ width: 1400, height: 900 });
  await open(page, "power", 50);
  for (const width of widths()) {
    const height = HEIGHTS[width % HEIGHTS.length];
    await page.setViewportSize({ width, height });
    await settle(page);
    await checkPair(page, `power ${width}x${height}`, width, height, problems);
  }
  expect(problems, problems.join("\n")).toEqual([]);
});

/**
 * Zen 50/50 split and Power rail geometry across mode switches while
 * a large wiki viewer is rebuilding (E2E_MOCK=1).
 *
 * Curiosity Engine's wiki-view main.css sets `body { display: flex }`.
 * That sheet is linked into the Switch Bay document. If the host lock
 * drops during a rebuild / Power ↔ Zen toggle, #root shrinks: Zen
 * loses the screen split and Power's rail sits left of a blank zone.
 *
 * The mock CE stylesheet is a stub, so this spec injects CE's body
 * flex rule and delays data.json to keep the viewer in a rebuild.
 */
import { test, expect, type Page } from "@playwright/test";
import { spawn, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { captureMock, mockExited, mockReport } from "./mockLog";

const MOCK_WS = "/tmp/switchbay-e2e-mock-ws";
const PORT = process.env.E2E_MODE_SPLIT_PORT || "41773";
const BASE = process.env.E2E_BASE_URL || `http://127.0.0.1:${PORT}`;

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "../../..");
const dist = path.join(repo, "frontend/dist");

/** CE wiki-view main.css host rules that leak into Switch Bay. */
const CE_HOST_CSS = `
html, body { height: 100%; margin: 0; }
body { display: flex; overflow: hidden; }
#sidebar { width: 280px; flex-shrink: 0; }
#graph-pane { flex: 1; position: relative; overflow: hidden; }
#graph { width: 100%; height: 100%; }
#graph svg { width: 100%; height: 100%; display: block; }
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

test.use({ baseURL: BASE, viewport: { width: 1400, height: 900 } });
test.setTimeout(90_000);

type Box = { left: number; right: number; width: number; top: number; height: number };

async function box(page: Page, selector: string): Promise<Box> {
  const rect = await page.locator(selector).first().boundingBox();
  expect(rect, `${selector} must be laid out`).toBeTruthy();
  return {
    left: rect!.x,
    right: rect!.x + rect!.width,
    width: rect!.width,
    top: rect!.y,
    height: rect!.height,
  };
}

async function settle(page: Page): Promise<void> {
  await page.evaluate(() => new Promise<void>((resolve) => {
    requestAnimationFrame(() => requestAnimationFrame(() => resolve()));
  }));
}

async function assertZenSplit(page: Page, tag: string): Promise<void> {
  const vw = page.viewportSize()!.width;
  const vh = page.viewportSize()!.height;
  const root = await box(page, "#root");
  const zen = await box(page, ".sy-zen");
  const left = await box(page, ".sy-zen-left");
  const right = await box(page, ".sy-zen-right");
  const divider = await box(page, ".sy-zen-divider");

  expect(root.width, `${tag}: #root width`).toBeGreaterThan(vw - 2);
  expect(zen.width, `${tag}: zen shell fills the window`).toBeGreaterThan(vw - 2);
  expect(Math.abs(zen.right - vw), `${tag}: zen right edge`).toBeLessThan(2);
  expect(left.width, `${tag}: left pane is half the window`).toBeGreaterThan(vw * 0.45);
  expect(left.width, `${tag}: left pane is half the window`).toBeLessThan(vw * 0.55);
  expect(right.width, `${tag}: right pane is half the window`).toBeGreaterThan(vw * 0.45);
  expect(right.width, `${tag}: right pane is half the window`).toBeLessThan(vw * 0.55);
  expect(Math.abs(left.width - right.width), `${tag}: 50/50 panes`).toBeLessThan(16);
  expect(Math.abs((left.width + divider.width + right.width) - zen.width), `${tag}: panes fill zen`).toBeLessThan(3);
  expect(left.height, `${tag}: left pane height`).toBeGreaterThan(vh * 0.8);
}

async function assertPowerRail(page: Page, tag: string): Promise<void> {
  const vw = page.viewportSize()!.width;
  const root = await box(page, "#root");
  const shell = await box(page, ".sy-shell");
  const rail = await box(page, ".sy-rail");
  const center = await box(page, ".sy-center");

  expect(root.width, `${tag}: #root width`).toBeGreaterThan(vw - 2);
  expect(shell.width, `${tag}: power shell fills the window`).toBeGreaterThan(vw - 2);
  expect(Math.abs(shell.right - vw), `${tag}: shell right edge`).toBeLessThan(2);
  expect(Math.abs(rail.right - vw), `${tag}: rail sits on the right edge`).toBeLessThan(2);
  expect(rail.width, `${tag}: rail width`).toBeGreaterThan(300);
  expect(rail.width, `${tag}: rail width`).toBeLessThan(400);
  expect(rail.left, `${tag}: rail is not shoved left`).toBeGreaterThan(vw - 400);
  expect(center.right, `${tag}: centre meets the rail`).toBeGreaterThan(rail.left - 2);
  expect(vw - rail.right, `${tag}: no blank zone right of the rail`).toBeLessThan(2);
}

async function openPower(page: Page): Promise<void> {
  await page.route("**/embed/ce/static/main.css", (route) =>
    route.fulfill({ contentType: "text/css", body: CE_HOST_CSS }),
  );
  await page.addInitScript(() => {
    localStorage.setItem("sy:ui-mode", "power");
    localStorage.setItem("sy:zen-split", "50");
    try { navigator.serviceWorker?.getRegistrations?.().then((rs) => rs.forEach((r) => r.unregister())); } catch { /* ignore */ }
  });
  const resp = await page.goto(BASE + "/", { waitUntil: "domcontentloaded" });
  expect(resp?.ok()).toBe(true);
  await page.locator(".sy-shell").waitFor({ timeout: 15_000 });
  const health = await page.evaluate(async () => (await fetch("/api/health")).json());
  expect(health.e2e_mock, "backend must be the labeled mock").toBe(true);
  await page.getByRole("tab", { name: "Graph" }).click();
  await page.locator(".sy-ce-atlas-embed-root #graph").waitFor({ state: "attached", timeout: 15_000 });
}

async function toggleMode(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Toggle Power / Zen mode" }).click();
}

test("Zen 50/50 and Power rail stay put across mode switches during wiki rebuild", async ({ page }) => {
  let delayData = false;
  await page.route("**/embed/ce/data.json", async (route) => {
    if (delayData) await new Promise((r) => setTimeout(r, 1800));
    await route.continue();
  });

  await openPower(page);
  await settle(page);
  await assertPowerRail(page, "power initial");

  // Graph remount ignores files_changed for 8s after first paint.
  await page.waitForTimeout(8200);

  // Large wiki rebuild: next data.json fetch stays in flight while we
  // flip shells. files_changed remounts the canvas.
  delayData = true;
  await page.evaluate(() => {
    window.dispatchEvent(new CustomEvent("sy:files-changed"));
  });
  // Debounce is 1.5s before the remount waits on data.json.
  await page.waitForTimeout(1600);

  await toggleMode(page);
  await page.locator(".sy-zen").waitFor({ timeout: 15_000 });
  await settle(page);
  await assertZenSplit(page, "zen during rebuild");

  await toggleMode(page);
  await page.locator(".sy-shell").waitFor({ timeout: 15_000 });
  await settle(page);
  await assertPowerRail(page, "power during rebuild");

  await toggleMode(page);
  await page.locator(".sy-zen").waitFor({ timeout: 15_000 });
  await settle(page);
  await assertZenSplit(page, "zen second toggle during rebuild");

  // Rebuild finishes; geometry must still hold after the viewer paints.
  delayData = false;
  await page.waitForTimeout(2000);
  await settle(page);
  await assertZenSplit(page, "zen after rebuild");

  await toggleMode(page);
  await page.locator(".sy-shell").waitFor({ timeout: 15_000 });
  await settle(page);
  await assertPowerRail(page, "power after rebuild");
});

test("mode split survives window resize, repeated toggles, and a dropped host class", async ({ page }) => {
  await openPower(page);
  await settle(page);
  await assertPowerRail(page, "power before resize");

  for (const size of [
    { width: 1280, height: 800 },
    { width: 1600, height: 1000 },
    { width: 1100, height: 720 },
    { width: 1400, height: 900 },
  ]) {
    await page.setViewportSize(size);
    await settle(page);
    await assertPowerRail(page, `power ${size.width}x${size.height}`);

    await toggleMode(page);
    await page.locator(".sy-zen").waitFor({ timeout: 15_000 });
    await settle(page);
    await assertZenSplit(page, `zen ${size.width}x${size.height}`);

    // A rebuild / session teardown used to drop this class while CE
    // CSS stayed linked. Layout must hold even if that happens.
    await page.evaluate(() => {
      document.body.classList.remove("sy-embed-hosting");
    });
    await settle(page);
    await assertZenSplit(page, `zen ${size.width}x${size.height} without host class`);

    await toggleMode(page);
    await page.locator(".sy-shell").waitFor({ timeout: 15_000 });
    await settle(page);
    await assertPowerRail(page, `power ${size.width}x${size.height} after zen`);
  }
});

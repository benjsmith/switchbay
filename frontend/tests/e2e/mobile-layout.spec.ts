/**
 * Phone-viewport layout against the isolated mocked backend (E2E_MOCK=1).
 *
 * Asserts no horizontal overflow, 44px tap targets on the chrome and
 * pane switcher, Tabs/Chat and Graph/Surface navigation, and a Settings
 * sheet that fits the window. A desktop guard keeps the three-column
 * Power shell and the side-by-side Zen split unchanged.
 */
import { test, expect, type Page } from "@playwright/test";
import { spawn, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { captureMock, mockExited, mockReport } from "./mockLog";

const MOCK_WS = "/tmp/switchbay-e2e-mock-ws";
const PORT = process.env.E2E_MOBILE_PORT || "41775";
const BASE = process.env.E2E_BASE_URL || `http://127.0.0.1:${PORT}`;

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "../../..");
const dist = path.join(repo, "frontend/dist");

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
  const ce = await fetch(`${BASE}/api/e2e/ce`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode: "stub", graph_tab: true }),
  });
  expect(ce.ok).toBe(true);
  const reset = await fetch(`${BASE}/api/product/select`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: "full" }),
  });
  expect(reset.ok).toBe(true);
});

test.afterAll(async () => {
  if (startedHere && mockProc && mockProc.pid) mockProc.kill("SIGTERM");
});

async function openApp(
  page: Page,
  mode: "power" | "zen",
  width: number,
  height: number,
  theme: "light" | "dark" = "light",
): Promise<void> {
  await page.setViewportSize({ width, height });
  await page.addInitScript(([m, t]) => {
    localStorage.setItem("sy:ui-mode", m as string);
    localStorage.setItem("switchbay.theme", t as string);
    try { navigator.serviceWorker?.getRegistrations?.().then((rs) => rs.forEach((r) => r.unregister())); } catch { /* ignore */ }
  }, [mode, theme] as const);
  const resp = await page.goto(BASE + "/", { waitUntil: "domcontentloaded" });
  expect(resp?.ok()).toBe(true);
  await page.locator(mode === "zen" ? ".sy-zen" : ".sy-shell").waitFor({ timeout: 15_000 });
  const health = await page.evaluate(async () => (await fetch("/api/health")).json());
  expect(health.e2e_mock, "backend must be the labeled mock").toBe(true);
}

async function pageOverflow(page: Page): Promise<number> {
  return page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
}

async function expectTappable(page: Page, locator: ReturnType<Page["locator"]>, label: string) {
  await expect(locator, label).toBeVisible();
  const box = await locator.boundingBox();
  expect(box, label).not.toBeNull();
  expect(box!.width, `${label} width`).toBeGreaterThanOrEqual(44);
  expect(box!.height, `${label} height`).toBeGreaterThanOrEqual(44);
  const vp = page.viewportSize()!;
  expect(box!.x, `${label} left`).toBeGreaterThanOrEqual(-0.5);
  expect(box!.x + box!.width, `${label} right`).toBeLessThanOrEqual(vp.width + 0.5);
}

function productMark(page: Page) {
  return page.locator('[data-testid="product-glyph"], [data-testid="product-gemstone"]').first();
}

async function expectProductNameReadable(page: Page, label: string) {
  const name = page.locator(".sy-product-name");
  await expect(name, label).toBeVisible();
  const metrics = await name.evaluate((el) => ({
    scrollWidth: el.scrollWidth,
    clientWidth: el.clientWidth,
    width: el.getBoundingClientRect().width,
  }));
  expect(metrics.width, `${label} width`).toBeGreaterThan(0);
  expect(metrics.scrollWidth, `${label} truncation`).toBeLessThanOrEqual(metrics.clientWidth);
}

test.describe("phone layout", () => {
  test.setTimeout(90_000);

  for (const [w, h] of [[390, 844], [360, 780]] as const) {
    for (const theme of ["light", "dark"] as const) {
      test(`power ${w}x${h} ${theme}: no overflow, tappable chrome, pane navigation`, async ({ page }) => {
        await openApp(page, "power", w, h, theme);
        expect(await pageOverflow(page)).toBeLessThanOrEqual(0);
        await expect(productMark(page)).toBeVisible();
        await expectTappable(page, productMark(page), "Product mark");
        await expectTappable(page, page.getByTestId("product-brand"), "Product brand");
        await expectProductNameReadable(page, `Workbench at ${w}px`);
        await expectTappable(page, page.getByRole("button", { name: "Settings", exact: true }), "Settings");
        await expectTappable(page, page.getByRole("button", { name: "More", exact: true }), "More");
        await expectTappable(page, page.getByRole("button", { name: "Browser sidebar", exact: true }), "Browser sidebar");
        const nav = page.getByRole("navigation", { name: "Workbench panes" });
        await expectTappable(page, nav.getByRole("button", { name: "Tabs" }), "Tabs pane");
        await expectTappable(page, nav.getByRole("button", { name: "Chat" }), "Chat pane");
        await expect(page.locator(".sy-center")).toBeVisible();
        await expect(page.locator(".sy-rail")).toBeHidden();
        await nav.getByRole("button", { name: "Chat" }).click();
        await expect(page.locator(".sy-rail")).toBeVisible();
        await expect(page.locator(".sy-center")).toBeHidden();
        await expectTappable(page, page.locator(".sy-rail-pickbtn"), "Chat model picker");
        await expectTappable(page, page.locator(".sy-thread-btn"), "Thread");
        await expectTappable(page, page.locator(".sy-thread-new").first(), "New thread");
        const share = page.locator(".sy-share-btn");
        if (await share.count()) await expectTappable(page, share, "Share");
        const composer = page.locator(".sy-rail-input");
        await expect(composer).toBeVisible();
        const cb = await composer.boundingBox();
        expect(cb!.width).toBeGreaterThanOrEqual(w - 32);
        expect(await pageOverflow(page)).toBeLessThanOrEqual(0);
        await nav.getByRole("button", { name: "Tabs" }).click();
        await expect(page.locator(".sy-center")).toBeVisible();
      });
    }
  }

  for (const [w, h] of [[390, 844], [360, 780]] as const) {
    test(`power ${w}x${h}: product name stays fully readable`, async ({ page }) => {
      await openApp(page, "power", w, h);
      const profiles = [
        ["full", "Workbench"],
        ["coding", "Coder"],
        ["science", "Scientist"],
        ["engineering", "Engineer"],
      ] as const;
      for (const [id, label] of profiles) {
        const selected = await fetch(`${BASE}/api/product/select`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id }),
        });
        expect(selected.ok).toBe(true);
        await page.reload({ waitUntil: "domcontentloaded" });
        await page.locator(".sy-shell").waitFor({ timeout: 15_000 });
        const name = page.locator(".sy-product-name");
        await expect(name).toBeVisible();
        await expect(name).toHaveText(label);
        const metrics = await name.evaluate((el) => ({
          scrollWidth: el.scrollWidth,
          clientWidth: el.clientWidth,
        }));
        expect(metrics.scrollWidth, `${label} at ${w}px`).toBeLessThanOrEqual(metrics.clientWidth);
        expect(metrics.clientWidth, `${label} width`).toBeGreaterThan(0);
        expect(await pageOverflow(page)).toBeLessThanOrEqual(0);
      }
      const reset = await fetch(`${BASE}/api/product/select`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: "full" }),
      });
      expect(reset.ok).toBe(true);
    });
  }

  test("Settings opens as a sheet that fits 390x844 and keeps Close reachable", async ({ page }) => {
    await openApp(page, "power", 390, 844);
    await page.getByRole("button", { name: "Settings", exact: true }).click();
    const sheet = page.locator(".sy-confirm.sy-settings");
    await expect(sheet).toBeVisible();
    const box = await sheet.boundingBox();
    expect(box!.x).toBeGreaterThanOrEqual(-0.5);
    expect(box!.y).toBeGreaterThanOrEqual(-0.5);
    expect(box!.width).toBeGreaterThanOrEqual(386);
    expect(box!.height).toBeGreaterThanOrEqual(800);
    expect(box!.x + box!.width).toBeLessThanOrEqual(390.5);
    expect(box!.y + box!.height).toBeLessThanOrEqual(844.5);
    const picker = sheet.getByTestId("settings-phone-picker");
    await expect(picker).toBeVisible();
    await expect(sheet.getByTestId("settings-catalog")).toBeHidden();
    const close = page.getByRole("button", { name: "Close", exact: true });
    await expect(close).toBeVisible();
    const closeBox = await close.boundingBox();
    expect(closeBox!.y + closeBox!.height).toBeLessThanOrEqual(844.5);
    expect(await pageOverflow(page)).toBeLessThanOrEqual(0);
    await close.click();
    await expect(sheet).toBeHidden();
    await page.getByTestId("product-brand").click();
    await page.getByTestId("product-settings").click();
    const productSheet = page.locator(".sy-product-settings");
    await expect(productSheet).toBeVisible();
    await productSheet.evaluate(async (el) => {
      await Promise.all(el.getAnimations().map((anim) => anim.finished.catch(() => undefined)));
    });
    await expectTappable(page, productSheet.getByTestId("product-settings-close"), "Product Close");
    await expectTappable(page, productSheet.getByTestId("product-restore-defaults"), "Restore defaults");
    await productSheet.getByTestId("product-settings-close").click();
    await expect(productSheet).toBeHidden();
  });

  for (const [w, h] of [[390, 844], [360, 780]] as const) {
    test(`zen Assistant ${w}x${h} switches Graph and Surface and keeps the chat pill`, async ({ page }) => {
      await fetch(`${BASE}/api/product/select`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: "helper" }),
      });
      await openApp(page, "zen", w, h);
      await expect(page.locator(".sy-zen")).toBeVisible();
      await expect(page.getByTestId("product-brand")).toContainText("Assistant");
      await expectProductNameReadable(page, `Assistant at ${w}px`);
      await expectTappable(page, productMark(page), "Zen product mark");
      await expectTappable(page, page.getByTestId("product-brand"), "Zen product brand");
      await expectTappable(page, page.locator(".sy-zen-brand-btn"), "Zen workspace chip");
      await expect(page.locator(".sy-zen-left")).toBeVisible();
      await expect(page.locator(".sy-zen-right")).toBeHidden();
      const nav = page.getByRole("navigation", { name: "Zen panes" });
      await expectTappable(page, nav.getByRole("button", { name: "Graph" }), "Graph pane");
      await expectTappable(page, nav.getByRole("button", { name: "Surface" }), "Surface pane");
      await nav.getByRole("button", { name: "Surface" }).click();
      await expect(page.locator(".sy-zen-right")).toBeVisible();
      await expect(page.locator(".sy-zen-left")).toBeHidden();
      await expect(page.locator(".sy-zen-pill")).toBeVisible();
      expect(await pageOverflow(page)).toBeLessThanOrEqual(0);
      await fetch(`${BASE}/api/product/select`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: "full" }),
      });
    });
  }
});

test.describe("desktop layout guard", () => {
  test("power at 1400x900 keeps three columns and no phone pane bar", async ({ page }) => {
    await openApp(page, "power", 1400, 900);
    await expect(page.getByRole("navigation", { name: "Workbench panes" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "More", exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Help", exact: true })).toBeVisible();
    await expect(page.locator("#sy-side")).toBeVisible();
    await expect(page.locator(".sy-center")).toBeVisible();
    await expect(page.locator(".sy-rail")).toBeVisible();
    const side = await page.locator("#sy-side").boundingBox();
    const center = await page.locator(".sy-center").boundingBox();
    const rail = await page.locator(".sy-rail").boundingBox();
    expect(side!.x).toBe(0);
    expect(center!.x).toBeGreaterThanOrEqual(side!.x + side!.width - 0.5);
    expect(rail!.x).toBeGreaterThanOrEqual(center!.x + center!.width - 0.5);
    expect(Math.abs(center!.height - rail!.height)).toBeLessThan(1);
    const mark = await productMark(page).boundingBox();
    expect(mark!.width).toBeGreaterThan(16);
    expect(mark!.width).toBeLessThan(40);
  });

  test("zen at 1400x900 keeps side-by-side panes, the divider, and no phone pane bar", async ({ page }) => {
    await openApp(page, "zen", 1400, 900);
    await expect(page.getByRole("navigation", { name: "Zen panes" })).toHaveCount(0);
    await expect(page.locator(".sy-zen-divider")).toBeVisible();
    await expect(page.locator(".sy-zen-left")).toBeVisible();
    await expect(page.locator(".sy-zen-right")).toBeVisible();
    const left = await page.locator(".sy-zen-left").boundingBox();
    const right = await page.locator(".sy-zen-right").boundingBox();
    expect(right!.x).toBeGreaterThanOrEqual(left!.x + left!.width - 0.5);
    expect(Math.abs(left!.height - right!.height)).toBeLessThan(1);
    await expect(page.locator(".sy-zen-chatbox")).toBeVisible();
    await expect(page.locator(".sy-zen-pill")).toHaveCount(0);
  });
});

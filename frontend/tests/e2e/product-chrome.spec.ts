/**
 * Product glyph chrome, dropdown, settings modal, and Global Yes/No.
 * Runs against the isolated mocked backend (E2E_MOCK=1).
 */
import { test, expect, type Page } from "@playwright/test";
import { spawn, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { captureMock, mockExited, mockReport } from "./mockLog";

const MOCK_WS = "/tmp/switchbay-e2e-mock-ws";
const PORT = process.env.E2E_PRODUCT_PORT || "41774";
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

test.afterEach(async () => {
  await fetch(`${BASE}/api/product/select`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: "full" }),
  });
});

async function open(page: Page, mode: "power" | "zen", theme: "light" | "dark", width: number) {
  await page.addInitScript(([m, t]) => {
    localStorage.setItem("sy:ui-mode", m as string);
    localStorage.setItem("switchbay.theme", t as string);
    document.documentElement.setAttribute("data-theme", t as string);
  }, [mode, theme] as const);
  await page.setViewportSize({ width, height: 800 });
  const resp = await page.goto(BASE + "/", { waitUntil: "domcontentloaded" });
  expect(resp?.ok()).toBe(true);
  await page.locator(mode === "zen" ? ".sy-zen" : ".sy-shell").waitFor({ timeout: 15_000 });
  await page.getByTestId("product-glyph").waitFor({ timeout: 15_000 });
}

const WIDTHS = [320, 420, 768, 1280];
const MODES: Array<"power" | "zen"> = ["power", "zen"];
const THEMES: Array<"light" | "dark"> = ["light", "dark"];

for (const mode of MODES) {
  for (const theme of THEMES) {
    for (const width of WIDTHS) {
      test(`glyph chrome ${mode} ${theme} ${width}px`, async ({ page }) => {
        await open(page, mode, theme, width);
        const gem = page.getByTestId("product-glyph");
        await expect(gem).toBeVisible();
        await expect(gem.locator("svg")).toBeVisible();
        await expect(page.locator(".sy-gemstone")).toHaveCount(0);
        await expect(page.getByTestId("product-gemstone")).toHaveCount(0);
        expect(await page.evaluate(() => document.documentElement.getAttribute("data-theme"))).toBe(theme);
        const svgBox = await gem.locator("svg").boundingBox();
        expect(svgBox).toBeTruthy();
        expect(svgBox!.width).toBeGreaterThanOrEqual(20);
        expect(svgBox!.height).toBeGreaterThanOrEqual(20);
        const painted = await gem.locator("svg").evaluate((svg) => {
          const shapes = [...svg.querySelectorAll("path, rect, circle, polygon, line, polyline")];
          const visible = (value: string) =>
            Boolean(value) && value !== "none" && value !== "transparent" && !value.endsWith(", 0)");
          const boxes = shapes.flatMap((node) => {
            const style = getComputedStyle(node);
            const strokeOn = visible(style.stroke) && Number.parseFloat(style.strokeWidth) > 0;
            const fillOn = visible(style.fill);
            if (!strokeOn && !fillOn) return [];
            const box = node.getBoundingClientRect();
            return [{ x: box.x, y: box.y, w: box.width, h: box.height }];
          });
          if (!boxes.length) return null;
          const left = Math.min(...boxes.map((b) => b.x));
          const top = Math.min(...boxes.map((b) => b.y));
          const right = Math.max(...boxes.map((b) => b.x + b.w));
          const bottom = Math.max(...boxes.map((b) => b.y + b.h));
          return { width: right - left, height: bottom - top };
        });
        expect(painted).toBeTruthy();
        expect(painted!.width).toBeGreaterThanOrEqual(16);
        expect(painted!.height).toBeGreaterThanOrEqual(16);
        const gemBox = await gem.boundingBox();
        expect(gemBox).toBeTruthy();
        expect(gemBox!.width).toBeGreaterThan(16);
        if (width > 420 || mode === "zen") {
          await expect(page.getByTestId("product-brand")).toBeVisible();
          await expect(page.getByTestId("product-brand")).toContainText("switchbay");
          await expect(page.getByTestId("product-brand")).toContainText("Workbench");
        }
        const ws = page.locator(".sy-ws-wrap").first();
        await expect(ws).toBeVisible();
        const wsBox = await ws.boundingBox();
        expect(wsBox).toBeTruthy();
        if (gemBox && wsBox) {
          const overlap = gemBox.x < wsBox.x + wsBox.width
            && gemBox.x + gemBox.width > wsBox.x
            && gemBox.y < wsBox.y + wsBox.height
            && gemBox.y + gemBox.height > wsBox.y;
          expect(overlap).toBe(false);
        }
      });
    }
  }
}

test("dropdown lists profiles and Settings and +", async ({ page }) => {
  await open(page, "power", "dark", 1280);
  await page.getByTestId("product-glyph").click();
  const menu = page.getByTestId("product-dropdown");
  await expect(menu).toBeVisible();
  await expect(menu).toContainText("Workbench");
  await expect(menu).toContainText("Coder");
  await expect(page.getByTestId("product-settings")).toBeVisible();
  await expect(page.getByTestId("product-add")).toBeVisible();
});

async function expectInsideViewport(page: Page, testId: string) {
  const box = await page.getByTestId(testId).boundingBox();
  const viewport = page.viewportSize();
  expect(box).toBeTruthy();
  expect(viewport).toBeTruthy();
  expect(box!.x).toBeGreaterThanOrEqual(0);
  expect(box!.y).toBeGreaterThanOrEqual(0);
  expect(box!.x + box!.width).toBeLessThanOrEqual(viewport!.width);
  expect(box!.y + box!.height).toBeLessThanOrEqual(viewport!.height);
}

test("settings modal opens over profile defaults", async ({ page }) => {
  await open(page, "power", "light", 1280);
  await page.getByTestId("product-brand").click();
  await page.getByTestId("product-settings").click();
  const modal = page.getByTestId("product-settings-modal");
  await expect(modal).toBeVisible();
  await expect(modal).toContainText("Graph on");
  await expect(page.getByTestId("product-wiki-default")).toBeVisible();
  await expect(page.getByTestId("product-wiki-default")).toHaveValue("unset");
  await page.getByTestId("product-wiki-default").selectOption("off");
  await expect(page.getByTestId("product-wiki-default")).toHaveValue("off");
  await expect(modal).toContainText("Live Preview");
  await expect(page.getByTestId("product-scope-workspace")).toBeVisible();
  await expect(page.getByTestId("product-scope-global")).toBeVisible();
});

test("settings actions stay inside a 1440x900 viewport", async ({ page }) => {
  await open(page, "power", "light", 1440);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.getByTestId("product-glyph").click();
  await page.getByTestId("product-settings").click();
  await expect(page.getByTestId("product-settings-modal")).toBeVisible();
  await expect(page.getByRole("button", { name: "Cancel" })).toBeVisible();
  await expect(page.getByTestId("product-settings-save")).toBeVisible();
  await expectInsideViewport(page, "product-settings-save");
  const cancel = await page.getByRole("button", { name: "Cancel" }).boundingBox();
  expect(cancel).toBeTruthy();
  expect(cancel!.y + cancel!.height).toBeLessThanOrEqual(900);
});

test("switching to Coder opens that profile landing tab", async ({ page }) => {
  await fetch(`${BASE}/api/product/select`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: "full" }),
  });
  await open(page, "power", "light", 1280);
  await page.getByTestId("product-glyph").click();
  await page.getByRole("option", { name: "Coder" }).click();
  await expect(page.getByTestId("product-brand")).toContainText("Coder");
  await expect(page.getByRole("tab", { name: "Agents" })).toHaveAttribute("aria-selected", "true");
});

test("global save warns Yes/No when a workspace is Workspace-scoped", async ({ page }) => {
  await open(page, "power", "dark", 1280);
  await page.getByTestId("product-glyph").click();
  await page.getByRole("option", { name: "Coder" }).click();
  await expect(page.getByTestId("product-brand")).toContainText("Coder");
  await page.getByTestId("product-glyph").click();
  await page.getByTestId("product-settings").click();
  await page.getByTestId("product-scope-global").click();
  await page.getByTestId("product-settings-save").click();
  const warn = page.getByTestId("product-global-warning");
  await expect(warn).toBeVisible();
  await expect(page.getByTestId("product-global-yes")).toBeVisible();
  await expect(page.getByTestId("product-global-no")).toBeVisible();
  await page.setViewportSize({ width: 1440, height: 900 });
  await expectInsideViewport(page, "product-global-yes");
  await expectInsideViewport(page, "product-global-no");
  await page.getByTestId("product-global-no").click();
  await expect(warn).toHaveCount(0);
});

test("Scientist hides Table and Live Preview", async ({ page }) => {
  await fetch(`${BASE}/api/product/select`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: "science" }),
  });
  await open(page, "power", "light", 1280);
  await expect(page.getByTestId("product-brand")).toContainText("Scientist");
  await expect(page.getByRole("tab", { name: "Table" })).toHaveCount(0);
  await expect(page.getByRole("tab", { name: "Live Preview" })).toHaveCount(0);
  await expect(page.getByRole("tab", { name: "Overview" })).toBeVisible();
  await page.screenshot({ path: "/opt/cursor/artifacts/scientist-tabs.png", fullPage: true });
});

test("Engineer profile settings list the RCA desk", async ({ page }) => {
  await fetch(`${BASE}/api/product/select`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: "engineering" }),
  });
  await open(page, "power", "dark", 1280);
  await expect(page.getByTestId("product-brand")).toContainText("Engineer");
  await page.getByTestId("product-glyph").click();
  await page.getByTestId("product-settings").click();
  const modal = page.getByTestId("product-settings-modal");
  await expect(modal).toBeVisible();
  await expect(modal).toContainText("RCA");
  await modal.screenshot({ path: "/opt/cursor/artifacts/engineer-rca-settings.png" });
});

test("Assistant locks Zen and keeps the simplified surface", async ({ page }) => {
  await fetch(`${BASE}/api/product/select`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: "helper" }),
  });
  await page.addInitScript(() => {
    localStorage.setItem("sy:ui-mode", "power");
    localStorage.setItem("sy:theme", "light");
  });
  await page.setViewportSize({ width: 1280, height: 800 });
  const resp = await page.goto(BASE + "/", { waitUntil: "domcontentloaded" });
  expect(resp?.ok()).toBe(true);
  await page.locator(".sy-zen").waitFor({ timeout: 15_000 });
  await expect(page.getByTestId("product-brand")).toContainText("Assistant");
  await expect(page.getByRole("button", { name: "Toggle Power / Zen mode" })).toBeDisabled();
  await expect(page.getByText("This tab crashed")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Agents" })).toBeVisible();
  await page.screenshot({ path: "/opt/cursor/artifacts/assistant-zen.png", fullPage: true });
});

async function openAssistant(page: Page) {
  await fetch(`${BASE}/api/product/select`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: "helper" }),
  });
  await page.addInitScript(() => {
    localStorage.setItem("sy:ui-mode", "zen");
    localStorage.setItem("sy:theme", "light");
  });
  await page.setViewportSize({ width: 1280, height: 800 });
  const resp = await page.goto(BASE + "/", { waitUntil: "domcontentloaded" });
  expect(resp?.ok()).toBe(true);
  await page.locator(".sy-zen").waitFor({ timeout: 15_000 });
}

test("Assistant keeps Chat on the simplified surface", async ({ page }) => {
  await openAssistant(page);
  await page.getByRole("button", { name: "Agents" }).click();
  await page.getByRole("menuitem", { name: /Chat/ }).click();
  await expect(page.getByText("type a message to begin")).toBeVisible();
});

test("Assistant Settings hides packs, MCP, Pi, wiki health, and comms", async ({ page }) => {
  await openAssistant(page);
  await page.getByRole("button", { name: "Settings" }).click();
  await expect(page.getByRole("heading", { name: "LLM providers" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Extension packs" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "MCP servers" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Optional rail harness · Pi" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Wiki health" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Comms streams" })).toHaveCount(0);
});

test("Assistant keeps Sharing available", async ({ page }) => {
  await openAssistant(page);
  await page.getByRole("button", { name: "Settings" }).click();
  await expect(page.getByRole("heading", { name: "Sharing and history" })).toBeVisible();
});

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
  await fetch(`${BASE}/api/e2e/seed`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ reset_product: true }),
  });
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
  await expect(modal).toContainText("Tabs shown");
  await expect(page.getByTestId("product-graph-toggle")).toBeVisible();
  await expect(modal).not.toContainText("Graph on");
  await expect(page.getByTestId("product-wiki-default")).toBeVisible();
  await expect(page.getByTestId("product-wiki-default")).toHaveValue("unset");
  await page.getByTestId("product-wiki-default").selectOption("off");
  await expect(page.getByTestId("product-wiki-default")).toHaveValue("off");
  await expect(page.getByTestId("product-save-status")).toHaveText("Saved");
  await expect(modal).toContainText("Live Preview");
  await expect(page.getByTestId("product-scope-workspace")).toBeVisible();
  await expect(page.getByTestId("product-scope-global")).toBeVisible();
  await expect(page.getByTestId("product-restore-defaults")).toBeVisible();
});

test("settings actions stay inside a 1440x900 viewport", async ({ page }) => {
  await open(page, "power", "light", 1440);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.getByTestId("product-glyph").click();
  await page.getByTestId("product-settings").click();
  await expect(page.getByTestId("product-settings-modal")).toBeVisible();
  await expect(page.getByTestId("product-settings-close")).toBeVisible();
  await expect(page.getByTestId("product-restore-defaults")).toBeVisible();
  await expectInsideViewport(page, "product-settings-close");
  await expectInsideViewport(page, "product-restore-defaults");
  const box = await page.getByTestId("product-settings-modal").boundingBox();
  expect(box).toBeTruthy();
  expect(box!.width).toBeGreaterThan(700);
  expect(box!.width).toBeLessThanOrEqual(920);
});

test("open catalog does not overflow horizontally at 1440x900", async ({ page }) => {
  await open(page, "power", "light", 1440);
  await page.setViewportSize({ width: 1440, height: 900 });
  await openSettings(page);
  const metrics = await page.getByTestId("product-settings-modal").evaluate((el) => ({
    scrollWidth: el.scrollWidth,
    clientWidth: el.clientWidth,
  }));
  expect(metrics.scrollWidth).toBe(metrics.clientWidth);
  const foot = await page.locator(".sy-ps-foot").evaluate((el) => ({
    scrollWidth: el.scrollWidth,
    clientWidth: el.clientWidth,
    width: el.getBoundingClientRect().width,
  }));
  expect(foot.scrollWidth).toBeLessThanOrEqual(foot.clientWidth);
  expect(foot.width).toBeLessThanOrEqual(metrics.clientWidth + 0.5);
});

test("Saved stays inside the modal after a live Display name edit", async ({ page }) => {
  await open(page, "power", "light", 1440);
  await page.setViewportSize({ width: 1440, height: 900 });
  await openSettings(page);
  await page.getByTestId("product-display-name").fill("Bench");
  const status = page.getByTestId("product-save-status");
  await expect(status).toHaveText("Saved");
  const modal = await page.getByTestId("product-settings-modal").boundingBox();
  const saved = await status.boundingBox();
  expect(modal).toBeTruthy();
  expect(saved).toBeTruthy();
  expect(saved!.y).toBeGreaterThanOrEqual(modal!.y - 0.5);
  expect(saved!.y + saved!.height).toBeLessThanOrEqual(modal!.y + modal!.height + 0.5);
  expect(saved!.x).toBeGreaterThanOrEqual(modal!.x - 0.5);
  expect(saved!.x + saved!.width).toBeLessThanOrEqual(modal!.x + modal!.width + 0.5);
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
  await expect(page.getByRole("tab", { name: "Live Preview" })).toHaveAttribute("aria-selected", "true");
});

test("global save warns Yes/No when a workspace is Workspace-scoped", async ({ page }) => {
  await open(page, "power", "dark", 1280);
  await page.getByTestId("product-glyph").click();
  await page.getByRole("option", { name: "Coder" }).click();
  await expect(page.getByTestId("product-brand")).toContainText("Coder");
  await page.getByTestId("product-glyph").click();
  await page.getByTestId("product-settings").click();
  await page.getByTestId("product-scope-workspace").click();
  await expect(page.getByTestId("product-save-status")).toHaveText("Saved");
  await page.getByTestId("product-scope-global").click();
  const warn = page.getByTestId("product-global-warning");
  await expect(warn).toBeVisible();
  await expect(warn).toContainText("/tmp/switchbay-e2e-mock-ws");
  await expect(page.getByTestId("product-global-yes")).toBeVisible();
  await expect(page.getByTestId("product-global-no")).toBeVisible();
  await page.setViewportSize({ width: 1440, height: 900 });
  await expectInsideViewport(page, "product-global-yes");
  await expectInsideViewport(page, "product-global-no");
  await page.getByTestId("product-global-no").click();
  await expect(warn).toHaveCount(0);
  await expect(page.getByTestId("product-scope-workspace")).toHaveClass(/sy-ps-scope--on/);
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
  await page.getByTestId("settings-section-agents").click();
  await expect(page.getByRole("heading", { name: "Extension packs" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "MCP servers" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Optional rail harness · Pi" })).toHaveCount(0);
  await page.getByTestId("settings-section-workspace").click();
  await expect(page.getByRole("heading", { name: "Wiki health" })).toHaveCount(0);
  await page.getByTestId("settings-section-sharing").click();
  await expect(page.getByRole("heading", { name: "Comms streams" })).toHaveCount(0);
});

test("Assistant keeps Sharing available", async ({ page }) => {
  await openAssistant(page);
  await page.getByRole("button", { name: "Settings" }).click();
  await page.getByTestId("settings-section-sharing").click();
  await expect(page.getByRole("heading", { name: "Sharing and history" })).toBeVisible();
});

async function openSettings(page: Page) {
  await page.getByTestId("product-glyph").click();
  await page.getByTestId("product-settings").click();
  await expect(page.getByTestId("product-settings-modal")).toBeVisible();
}

test("live edit persists without Save and Workspace stays local", async ({ page }) => {
  await open(page, "power", "light", 1440);
  await page.setViewportSize({ width: 1440, height: 900 });
  await openSettings(page);
  await page.getByTestId("product-scope-workspace").click();
  await expect(page.getByTestId("product-save-status")).toHaveText("Saved");
  await page.getByTestId("product-display-name").fill("Bench");
  await expect.poll(async () => {
    const body = await (await fetch(`${BASE}/api/product`)).json() as { display_name: string };
    return body.display_name;
  }).toBe("Bench");
  const body = await (await fetch(`${BASE}/api/product`)).json() as { display_name: string; scope: string };
  expect(body.display_name).toBe("Bench");
  expect(body.scope).toBe("workspace");
  await expect(page.getByRole("button", { name: "Save", exact: true })).toHaveCount(0);
});

test("admin lock disables the catalog, restore, and live edits", async ({ page }) => {
  await fetch(`${BASE}/api/e2e/seed`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ product_locked: true }),
  });
  await open(page, "power", "dark", 1280);
  await openSettings(page);
  await expect(page.getByTestId("product-lock-banner")).toBeVisible();
  await expect(page.getByTestId("product-restore-defaults")).toBeDisabled();
  await expect(page.getByTestId("product-restore-reason")).toContainText("organisation");
  await expect(page.getByTestId("product-display-name")).toBeDisabled();
  await expect(page.getByTestId("product-create-custom")).toBeDisabled();
  await expect(page.getByTestId("product-scope-global")).toBeDisabled();
});

test("preset restore works in Workspace and Global, and undo reverses it", async ({ page }) => {
  await fetch(`${BASE}/api/product/select`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: "coding" }),
  });
  await open(page, "power", "light", 1440);
  await openSettings(page);
  await expect(page.getByTestId("product-restore-defaults")).toBeDisabled();
  await page.getByTestId("product-scope-workspace").click();
  await page.getByTestId("product-graph-toggle").check();
  await expect(page.getByTestId("product-save-status")).toHaveText("Saved");
  await expect(page.getByTestId("product-restore-defaults")).toBeEnabled();
  await page.getByTestId("product-restore-defaults").click();
  await expect(page.getByTestId("product-graph-toggle")).not.toBeChecked();
  await page.getByTestId("product-undo").click();
  await expect(page.getByTestId("product-graph-toggle")).toBeChecked();
  await page.getByTestId("product-restore-defaults").click();
  await page.getByTestId("product-scope-global").click();
  await page.getByTestId("product-global-yes").click();
  await page.getByTestId("product-graph-toggle").check();
  await expect(page.getByTestId("product-save-status")).toHaveText("Saved");
  await page.getByTestId("product-restore-defaults").click();
  await expect(page.getByTestId("product-graph-toggle")).not.toBeChecked();
  const body = await (await fetch(`${BASE}/api/product`)).json() as { scope: string; graph: boolean };
  expect(body.scope).toBe("global");
  expect(body.graph).toBe(false);
});

test("custom create, edit, restore, undo, and delete stay inside the modal", async ({ page }) => {
  await open(page, "power", "dark", 1440);
  await openSettings(page);
  await page.getByTestId("product-create-custom").click();
  await page.getByTestId("product-create-name").fill("Field notes");
  await page.getByTestId("product-create-confirm").click();
  await page.getByTestId("product-create-skip-glyph").click();
  await expect(page.getByTestId("product-settings-modal")).toContainText("Field notes");
  await expect(page.getByTestId("product-restore-defaults")).toBeDisabled();
  await page.getByTestId("product-scope-workspace").click();
  await page.getByTestId("product-display-name").fill("Field notes edited");
  await expect(page.getByTestId("product-save-status")).toHaveText("Saved");
  await page.getByTestId("product-restore-defaults").click();
  await expect(page.getByTestId("product-display-name")).toHaveValue("Field notes");
  await page.getByTestId("product-undo").click();
  await expect(page.getByTestId("product-display-name")).toHaveValue("Field notes edited");
  await page.getByTestId("product-scope-global").click();
  await page.getByTestId("product-display-name").fill("Field notes global");
  await expect(page.getByTestId("product-save-status")).toHaveText("Saved");
  await page.getByTestId("product-restore-defaults").click();
  await expect(page.getByTestId("product-display-name")).toHaveValue("Field notes");
  await page.getByTestId("product-delete-custom").click();
  await page.getByTestId("product-delete-yes").click();
  await expect(page.getByTestId("product-brand")).toContainText("Workbench");
});

test("main Settings catalog lists the top-level sections", async ({ page }) => {
  await open(page, "power", "light", 1440);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  const modal = page.locator(".sy-confirm.sy-settings");
  await expect(modal).toBeVisible();
  await expect(modal.getByTestId("settings-catalog")).toBeVisible();
  await expect(modal.getByTestId("settings-section-models")).toHaveText("Models");
  await expect(modal.getByTestId("settings-section-voice")).toHaveText("Voice");
  await expect(modal.getByTestId("settings-section-agents")).toHaveText("Agents and tools");
  await expect(modal.getByTestId("settings-section-workspace")).toHaveText("Workspace");
  await expect(modal.getByTestId("settings-section-sharing")).toHaveText("Sharing and history");
  await expect(modal.getByRole("heading", { name: "LLM providers" })).toBeVisible();
  await modal.getByTestId("settings-section-agents").click();
  await expect(modal.getByRole("heading", { name: "Permissions" })).toBeVisible();
  await expect(modal.getByRole("heading", { name: "LLM providers" })).toBeHidden();
  const metrics = await modal.evaluate((el) => ({
    scrollWidth: el.scrollWidth,
    clientWidth: el.clientWidth,
  }));
  expect(metrics.scrollWidth).toBe(metrics.clientWidth);
  const pageOverflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(pageOverflow).toBeLessThanOrEqual(0);
});

test("main Settings shows Saved after an immediate change", async ({ page }) => {
  await open(page, "power", "light", 1440);
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  const modal = page.locator(".sy-confirm.sy-settings");
  await modal.getByTestId("settings-section-agents").click();
  const web = modal.locator(".sy-web-policy").first();
  await web.getByRole("button", { name: "on", exact: true }).click();
  await expect(modal.getByTestId("settings-save-status")).toHaveText("Saved");
});

test("phone Settings catalog keeps the section list off the first screen", async ({ page }) => {
  await open(page, "power", "light", 390);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  const modal = page.locator(".sy-confirm.sy-settings");
  await expect(modal).toBeVisible();
  await expect(modal.getByTestId("settings-phone-picker")).toBeVisible();
  await expect(modal.getByTestId("settings-catalog")).toBeHidden();
  await expect(modal.getByRole("heading", { name: "LLM providers" })).toBeVisible();
  await modal.getByTestId("settings-phone-picker").click();
  await expect(modal.getByTestId("settings-catalog")).toBeVisible();
  await modal.getByTestId("settings-section-voice").click();
  await expect(modal.getByRole("heading", { name: "Local voice" })).toBeVisible();
  await expect(modal.getByRole("button", { name: "Close", exact: true })).toBeVisible();
});

test("phone catalog uses a compact picker and keeps Restore defaults visible", async ({ page }) => {
  await open(page, "power", "light", 390);
  await page.setViewportSize({ width: 390, height: 844 });
  await openSettings(page);
  const sheet = page.getByTestId("product-settings-modal");
  await sheet.evaluate(async (el) => {
    await Promise.all(el.getAnimations().map((anim) => anim.finished.catch(() => undefined)));
  });
  const box = await sheet.boundingBox();
  expect(box!.width).toBeGreaterThanOrEqual(386);
  expect(box!.height).toBeGreaterThanOrEqual(800);
  await expect(page.getByTestId("product-phone-picker")).toBeVisible();
  await expect(page.getByTestId("product-restore-defaults")).toBeVisible();
  await expect(page.locator(".sy-ps-list")).toBeHidden();
  await page.getByTestId("product-phone-picker").click();
  await expect(page.locator(".sy-ps-list")).toBeVisible();
  await expect(page.getByRole("button", { name: "Coder" })).toBeVisible();
  await page.getByRole("button", { name: "Back to profile" }).click();
  await expect(page.getByTestId("product-restore-defaults")).toBeVisible();
});

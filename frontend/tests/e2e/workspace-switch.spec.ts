/**
 * Immediate workspace switching against the isolated mocked backend.
 *
 * Selecting a large workspace must update the switcher and show loading
 * before the delayed hydrate/graph response finishes. A later rapid
 * switch must ignore the stale large-workspace hello.
 */
import { test, expect, type Page } from "@playwright/test";
import { spawn, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { captureMock, mockExited, mockReport } from "./mockLog";

const MOCK_WS = "/tmp/switchbay-e2e-mock-ws";
const MOCK_WS_B = "/tmp/switchbay-e2e-mock-ws-b";
const MOCK_LARGE = "/tmp/switchbay-e2e-biocure";
const PORT = process.env.E2E_WS_SWITCH_PORT || "41773";
const BASE = process.env.E2E_BASE_URL || `http://127.0.0.1:${PORT}`;

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "../../..");
const dist = path.join(repo, "frontend/dist");

let mockProc: ChildProcess | null = null;

async function waitHealth(url: string, timeoutMs = 20_000): Promise<void> {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    if (mockExited()) break;
    try {
      const r = await fetch(`${url}/api/health`);
      if (r.ok) {
        const body = await r.json();
        if (body.e2e_mock === true) return;
        throw new Error("refusing non-fixture backend");
      }
    } catch (e) {
      if (String(e).includes("refusing")) throw e;
    }
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error(`mock backend did not become healthy at ${url}\n${mockReport()}`);
}

async function seedDelays(): Promise<void> {
  const r = await fetch(`${BASE}/api/e2e/seed`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      reset_workspace: true,
      hydrate_delay: { [MOCK_LARGE]: 2.0 },
      graph_delay: { [MOCK_LARGE]: 2.0 },
      fail_switch: [],
      emit_stale_hello: true,
    }),
  });
  expect(r.ok).toBe(true);
}

async function gotoPower(page: Page): Promise<void> {
  await page.addInitScript(() => {
    localStorage.setItem("sy:ui-mode", "power");
    try { navigator.serviceWorker?.getRegistrations?.().then((rs) => rs.forEach((r) => r.unregister())); } catch { /* ignore */ }
  });
  const resp = await page.goto(BASE + "/", { waitUntil: "domcontentloaded" });
  expect(resp?.ok()).toBe(true);
  await page.locator(".sy-shell").waitFor({ timeout: 15_000 });
  const health = await page.evaluate(async () => (await fetch("/api/health")).json());
  expect(health.e2e_mock).toBe(true);
  await expect(page.locator(".sy-ws-trigger")).toContainText("switchbay-e2e-mock-ws");
}

async function pickWorkspace(page: Page, absPath: string): Promise<void> {
  await page.locator(".sy-ws-trigger").click();
  await page.locator(`.sy-ws-item[title="${absPath}"]`).click();
}

test.beforeAll(async () => {
  if (!fs.existsSync(path.join(dist, "index.html"))) {
    throw new Error("frontend/dist missing — build before Playwright");
  }
  mockProc = spawn(
    "uv",
    [
      "run", "--no-sync", "python",
      path.join(here, "mock_backend.py"),
      "--host", "127.0.0.1",
      "--port", PORT,
      "--dist", dist,
    ],
    { cwd: repo, env: { ...process.env, PYTHONPATH: path.join(repo, "src") }, stdio: "pipe" },
  );
  captureMock(mockProc);
  await waitHealth(BASE);
});

test.afterAll(async () => {
  if (mockProc && mockProc.pid) mockProc.kill("SIGTERM");
});

test.beforeEach(async () => {
  await seedDelays();
});

test.use({ baseURL: BASE, viewport: { width: 1400, height: 900 } });
test.setTimeout(90_000);

test("selecting a large workspace updates the switcher before hydrate finishes", async ({ page }) => {
  await gotoPower(page);
  const trigger = page.locator(".sy-ws-trigger");
  await pickWorkspace(page, MOCK_LARGE);
  await expect(trigger).toContainText("switchbay-e2e-biocure", { timeout: 500 });
  await expect(trigger).toContainText("Loading…", { timeout: 500 });
  await expect(trigger).not.toContainText("Loading…", { timeout: 8_000 });
  await expect(trigger).toContainText("switchbay-e2e-biocure");
  await expect(trigger).toContainText("default");
});

test("rapid workspace switches settle on the latest choice", async ({ page }) => {
  await gotoPower(page);
  const trigger = page.locator(".sy-ws-trigger");
  await pickWorkspace(page, MOCK_LARGE);
  await expect(trigger).toContainText("switchbay-e2e-biocure", { timeout: 500 });
  await pickWorkspace(page, MOCK_WS_B);
  await expect(trigger).toContainText("switchbay-e2e-mock-ws-b", { timeout: 500 });
  await page.waitForTimeout(2_400);
  await expect(trigger).toContainText("switchbay-e2e-mock-ws-b");
  await expect(trigger).not.toContainText("switchbay-e2e-biocure");
  const health = await page.evaluate(async () => (await fetch("/api/health")).json());
  expect(health.workspace).toBe(MOCK_WS_B);
});

test("a failed switch restores the previous workspace and transcript", async ({ page }) => {
  const transcriptSeed = await fetch(`${BASE}/api/e2e/seed`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      rail_events_by_ws: {
        [MOCK_WS]: [{
          event_id: 1,
          thread_id: "th-e2e",
          created_at: 0,
          kind: "user",
          source: "user",
          actor: null,
          summary: "e2e prior transcript",
          payload: null,
          ref_id: null,
          run_id: null,
        }],
        [MOCK_LARGE]: [{
          event_id: 2,
          thread_id: "th-e2e",
          created_at: 0,
          kind: "user",
          source: "user",
          actor: null,
          summary: "biocure destination transcript",
          payload: null,
          ref_id: null,
          run_id: null,
        }],
      },
    }),
  });
  expect(transcriptSeed.ok).toBe(true);
  await gotoPower(page);
  const trigger = page.locator(".sy-ws-trigger");
  const rail = page.locator(".sy-rail-stream");
  await expect(rail).toBeVisible();
  await expect(rail).toContainText("e2e prior transcript");
  const before = await rail.innerText();
  expect(before).toContain("e2e prior transcript");
  const seed = await fetch(`${BASE}/api/e2e/seed`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ fail_switch: [MOCK_LARGE] }),
  });
  expect(seed.ok).toBe(true);
  await pickWorkspace(page, MOCK_LARGE);
  await expect(page.locator(".sy-toast")).toContainText("workspace switch failed");
  await expect(trigger).toContainText("switchbay-e2e-mock-ws");
  await expect(trigger).not.toContainText("Loading…");
  await expect(trigger).not.toContainText("switchbay-e2e-biocure");
  await expect(rail).not.toContainText("Loading workspace");
  await expect(rail).toContainText("e2e prior transcript");
  await expect(rail).not.toContainText("refetch decoy transcript");
  await expect(rail).not.toContainText("biocure destination transcript");
  await expect(rail).not.toContainText("type a message to begin");
  await page.waitForTimeout(400);
  expect(await rail.innerText()).toBe(before);
});

const PROFILES = ["full", "coding", "science", "engineering", "helper"] as const;

async function setCeStub(): Promise<void> {
  const r = await fetch(`${BASE}/api/e2e/ce`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode: "stub", graph_tab: true }),
  });
  expect(r.ok).toBe(true);
}

async function selectProfile(page: Page, name: string): Promise<void> {
  await page.getByTestId("product-glyph").click();
  await page.getByRole("option", { name }).click();
  await expect(page.getByTestId("product-brand")).toContainText(name, { timeout: 8_000 });
}

async function openZenBrowser(page: Page): Promise<void> {
  const saved = await fetch(`${BASE}/api/product/save`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      scope: "workspace",
      definition: { zen_surfaces: ["browser", "agents", "chat"] },
    }),
  });
  expect(saved.ok).toBe(true);
  await page.locator(".sy-zen").waitFor({ timeout: 10_000 });
  await page.locator(".sy-zen-surf-pickbtn").click();
  const browserItem = page.getByRole("menuitem", { name: /Browser/ });
  await expect(browserItem).toBeVisible();
  await browserItem.click();
}

async function assertSidebarStyled(page: Page): Promise<void> {
  const header = page.locator(".sy-ce-sidebar-root .type-group-header").first();
  await expect(header).toBeVisible({ timeout: 15_000 });
  await expect(header).toHaveCSS("display", "flex");
  const row = page.locator(".sy-ce-sidebar-root .sidebar-row").first();
  await expect(row).toBeVisible();
  await expect(row).toHaveCSS("display", "flex");
  await expect(page.locator(".sy-ce-sidebar-root .group-chev").first()).toBeVisible();
}

const PROFILE_NAMES: Record<(typeof PROFILES)[number], string> = {
  full: "Workbench",
  coding: "Coder",
  science: "Scientist",
  engineering: "Engineer",
  helper: "Assistant",
};

test("BROWSER sidebar stays styled after a workspace switch under each profile", async ({ page }) => {
  await setCeStub();
  await gotoPower(page);
  for (const profile of PROFILES) {
    await selectProfile(page, PROFILE_NAMES[profile]);
    if (profile === "helper") {
      await openZenBrowser(page);
    }
    await pickWorkspace(page, MOCK_WS_B);
    await expect(page.locator(".sy-ws-trigger")).toContainText("switchbay-e2e-mock-ws-b", { timeout: 8_000 });
    if (profile === "helper") {
      await openZenBrowser(page);
    }
    await assertSidebarStyled(page);
    await pickWorkspace(page, MOCK_WS);
    await expect(page.locator(".sy-ws-trigger")).toContainText("switchbay-e2e-mock-ws", { timeout: 8_000 });
  }
});

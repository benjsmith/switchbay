
import { test, expect, type Page } from "@playwright/test";
import { spawn, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { captureMock, mockExited, mockReport } from "./mockLog";

/**
 * The rail's permission card has an optional reason field. A deny sends the
 * typed reason to /api/permission/decide (so the agent sees it); an approve
 * never sends one; a blank reason is left out.
 */
const MOCK_WS = "/tmp/switchbay-e2e-mock-ws";
const PORT = process.env.E2E_PERM_PORT || "41772";
const BASE = process.env.E2E_BASE_URL || `http://127.0.0.1:${PORT}`;

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "../../..");
const dist = path.join(repo, "frontend/dist");

let mockProc: ChildProcess | null = null;
let startedHere = false;
const pendingSnapshot = new WeakMap<Page, Promise<unknown>>();

async function holdPending(hold: boolean): Promise<void> {
  const r = await fetch(BASE + "/api/e2e/pending-hold", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ hold }),
  });
  expect(r.ok).toBe(true);
}

async function waitHealth(url: string, timeoutMs = 20_000): Promise<void> {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    if (mockExited()) break;
    try {
      const r = await fetch(url + "/api/health");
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
    const r = await fetch(BASE + "/api/health");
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
});

test.afterAll(async () => {
  if (startedHere && mockProc && mockProc.pid) mockProc.kill("SIGTERM");
});

test.afterEach(async () => {
  await holdPending(false);
});

async function open(page: Page): Promise<void> {
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.addInitScript(() => localStorage.setItem("sy:ui-mode", "power"));
  // Hold the hydrate snapshot until the card is on screen, so a late
  // empty response cannot race past the assertions unnoticed.
  await holdPending(true);
  pendingSnapshot.set(
    page,
    page.waitForResponse(
      (r) => r.url().includes("/api/permission/pending") && r.ok(),
      { timeout: 15_000 },
    ),
  );
  const resp = await page.goto(BASE + "/", { waitUntil: "domcontentloaded" });
  expect(resp?.ok()).toBe(true);
  await page.locator(".sy-shell").waitFor({ timeout: 15_000 });
  const health = await page.evaluate(async () => (await fetch("/api/health")).json());
  expect(health.e2e_mock, "backend must be the labeled mock").toBe(true);
}

async function pushCard(page: Page, reqId: string): Promise<void> {
  // Retry until the page's socket is connected and shows the card.
  await expect(async () => {
    await page.request.post(BASE + "/api/e2e/push", {
      data: {
        type: "permission_request",
        req_id: reqId,
        provider: "grok-build",
        tool: "write",
        tool_input: { file_path: "/tmp/x.json" },
        pattern: "write(/tmp/x.json)",
        run_id: null,
        thread_id: null,
        origin: "~/proj",
        origin_path: null,
      },
    });
    await expect(page.locator(".sy-rail-permission").first()).toBeVisible({ timeout: 1500 });
    await expect(page.getByRole("textbox", { name: "Reason for denying (optional)" })).toBeVisible({ timeout: 1500 });
  }).toPass({ timeout: 15_000 });
  await holdPending(false);
  await pendingSnapshot.get(page);
  await expect(page.getByRole("textbox", { name: "Reason for denying (optional)" })).toBeVisible();
}

async function decisions(page: Page): Promise<Record<string, unknown>[]> {
  const r = await page.request.get(BASE + "/api/e2e/permission-decisions");
  return (await r.json()).decisions;
}

test.describe("permission card reason", () => {
  test.setTimeout(90_000);

  test("Deny sends the typed reason", async ({ page }) => {
    await open(page);
    await pushCard(page, "perm-deny-1");
    const field = page.getByRole("textbox", { name: "Reason for denying (optional)" });
    await expect(field).toBeVisible();
    await field.fill("  save it with create_report instead  ");
    await page.getByRole("button", { name: "Deny", exact: true }).click();
    await expect.poll(async () => (await decisions(page)).some((d) => d.req_id === "perm-deny-1")).toBe(true);
    const d = (await decisions(page)).find((x) => x.req_id === "perm-deny-1")!;
    expect(d.decision).toBe("deny");
    expect(d.reason).toBe("save it with create_report instead");
  });

  test("a blank reason is left out of the deny", async ({ page }) => {
    await open(page);
    await pushCard(page, "perm-deny-2");
    await page.getByRole("textbox", { name: "Reason for denying (optional)" }).fill("   ");
    await page.getByRole("button", { name: "Deny", exact: true }).click();
    await expect.poll(async () => (await decisions(page)).some((d) => d.req_id === "perm-deny-2")).toBe(true);
    const d = (await decisions(page)).find((x) => x.req_id === "perm-deny-2")!;
    expect(d.decision).toBe("deny");
    expect("reason" in d).toBe(false);
  });

  test("Enter in the field denies with the reason", async ({ page }) => {
    await open(page);
    await pushCard(page, "perm-enter-1");
    const field = page.getByRole("textbox", { name: "Reason for denying (optional)" });
    await expect(field).toBeVisible();
    await field.fill("not in this workspace");
    await field.press("Enter");
    await expect.poll(async () => (await decisions(page)).some((d) => d.req_id === "perm-enter-1")).toBe(true);
    const d = (await decisions(page)).find((x) => x.req_id === "perm-enter-1")!;
    expect(d).toMatchObject({ decision: "deny", reason: "not in this workspace" });
  });

  test("Approve never sends the reason", async ({ page }) => {
    await open(page);
    await pushCard(page, "perm-approve-1");
    await page.getByRole("textbox", { name: "Reason for denying (optional)" }).fill("typed but approved");
    await page.getByRole("button", { name: "Approve once", exact: true }).click();
    await expect.poll(async () => (await decisions(page)).some((d) => d.req_id === "perm-approve-1")).toBe(true);
    const d = (await decisions(page)).find((x) => x.req_id === "perm-approve-1")!;
    expect(d.decision).toBe("approve");
    expect("reason" in d).toBe(false);
  });

  test("the field goes away once the card is settled", async ({ page }) => {
    await open(page);
    await pushCard(page, "perm-settle-1");
    await page.getByRole("button", { name: "Deny", exact: true }).click();
    await expect(page.getByRole("textbox", { name: "Reason for denying (optional)" })).toHaveCount(0);
  });
});

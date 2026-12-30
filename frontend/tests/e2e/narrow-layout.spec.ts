/**
 * Narrow-window layout against the isolated mocked backend (E2E_MOCK=1).
 *
 * - Power mode: below 760 px the Browser column is a drawer that a top-bar
 *   button opens (aria-expanded, Escape and backdrop close it, focus goes
 *   in and comes back, Tab stays inside, reduced motion is honoured). The
 *   button does not exist on a wide window, where the column stays put.
 *   Tabs and Chat share one pane, switched from the bottom bar.
 * - Zen mode: below 760 px the graph and the surface each take the full
 *   pane, switched from the bottom bar, the pane divider is gone, nothing
 *   leaves the window, the Browser columns stack, surfaces end above the
 *   chat pill, and the chat box starts as its pill and opens to a
 *   full-width box. At 320 px the graph chips sit in a row and the Power
 *   chat pane leaves the thread room.
 * - The Intro deck (docs/intro_and_bench.html) fits every slide at phone
 *   widths with no sideways overflow on the page, content scrolls clear of
 *   the deck controls, and the Power interface screenshot fits and zooms on tap.
 */
import { test, expect, type Page } from "@playwright/test";
import { spawn, type ChildProcess } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { captureMock, mockExited, mockReport } from "./mockLog";

const MOCK_WS = "/tmp/switchbay-e2e-mock-ws";
const PORT = process.env.E2E_NARROW_PORT || "41771";
const BASE = process.env.E2E_BASE_URL || `http://127.0.0.1:${PORT}`;

const here = path.dirname(fileURLToPath(import.meta.url));
const repo = path.resolve(here, "../../..");
const dist = path.join(repo, "frontend/dist");
const deckPath = path.join(repo, "docs/intro_and_bench.html");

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
  const r = await fetch(`${BASE}/api/e2e/ce`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode: "stub", graph_tab: true }),
  });
  expect(r.ok).toBe(true);
});

test.afterAll(async () => {
  if (startedHere && mockProc && mockProc.pid) mockProc.kill("SIGTERM");
});

async function openApp(page: Page, mode: "power" | "zen", width: number, height: number): Promise<void> {
  await page.setViewportSize({ width, height });
  await page.addInitScript((m) => {
    localStorage.setItem("sy:ui-mode", m as string);
    try { navigator.serviceWorker?.getRegistrations?.().then((rs) => rs.forEach((r) => r.unregister())); } catch { /* ignore */ }
  }, mode);
  const resp = await page.goto(BASE + "/", { waitUntil: "domcontentloaded" });
  expect(resp?.ok()).toBe(true);
  await page.locator(mode === "zen" ? ".sy-zen" : ".sy-shell").waitFor({ timeout: 15_000 });
  const health = await page.evaluate(async () => (await fetch("/api/health")).json());
  expect(health.e2e_mock, "backend must be the labeled mock").toBe(true);
}

async function pageOverflow(page: Page): Promise<number> {
  return page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
}

test.describe("Power: Browser sidebar toggle", () => {
  test.setTimeout(90_000);

  test("is a labelled button that opens and closes the sidebar at phone width", async ({ page }) => {
    await openApp(page, "power", 390, 844);
    const toggle = page.getByRole("button", { name: "Browser sidebar", exact: true });
    const side = page.locator("#sy-side");
    await expect(toggle).toBeVisible();
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await expect(toggle).toHaveAttribute("aria-controls", "sy-side");
    await expect(side).toBeHidden();

    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
    await expect(side).toBeVisible();
    // The drawer slides in, so wait for it to come to rest.
    await expect.poll(async () => (await side.boundingBox())?.x ?? -999).toBeGreaterThanOrEqual(-0.5);
    const box = await side.boundingBox();
    expect(box!.x + box!.width).toBeLessThanOrEqual(390.5);
    expect(box!.width).toBeGreaterThan(200);
    // Focus moves into the drawer.
    await expect.poll(() => page.evaluate(() => !!document.activeElement?.closest("#sy-side"))).toBe(true);
    expect(await pageOverflow(page)).toBeLessThanOrEqual(0);

    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await expect(side).toBeHidden();
  });

  test("opens from the keyboard, Escape closes it and focus returns to the button", async ({ page }) => {
    await openApp(page, "power", 390, 844);
    const toggle = page.getByRole("button", { name: "Browser sidebar", exact: true });
    const side = page.locator("#sy-side");
    await toggle.focus();
    await page.keyboard.press("Enter");
    await expect(side).toBeVisible();
    await expect(toggle).toHaveAttribute("aria-expanded", "true");

    await page.keyboard.press("Escape");
    await expect(side).toBeHidden();
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await expect(toggle).toBeFocused();

    await page.keyboard.press("Space");
    await expect(side).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(side).toBeHidden();
    await expect(toggle).toBeFocused();
  });

  test("keeps Tab inside the open sidebar and closes from the backdrop", async ({ page }) => {
    await openApp(page, "power", 390, 844);
    const toggle = page.getByRole("button", { name: "Browser sidebar", exact: true });
    const side = page.locator("#sy-side");
    await toggle.click();
    await expect(side).toBeVisible();
    for (let i = 0; i < 40; i++) {
      await page.keyboard.press("Tab");
      const inside = await page.evaluate(() => !!document.activeElement?.closest("#sy-side"));
      expect(inside, `Tab ${i + 1} left the sidebar`).toBe(true);
    }
    for (let i = 0; i < 40; i++) {
      await page.keyboard.press("Shift+Tab");
      const inside = await page.evaluate(() => !!document.activeElement?.closest("#sy-side"));
      expect(inside, `Shift+Tab ${i + 1} left the sidebar`).toBe(true);
    }
    await page.locator(".sy-side-backdrop").click({ position: { x: 370, y: 300 } });
    await expect(side).toBeHidden();
    await expect(toggle).toBeFocused();
  });

  test("closes from its own close button", async ({ page }) => {
    await openApp(page, "power", 320, 700);
    const toggle = page.getByRole("button", { name: "Browser sidebar", exact: true });
    await toggle.click();
    const close = page.getByRole("button", { name: "Close sidebar", exact: true });
    await expect(close).toBeVisible();
    await expect(close).toBeFocused();
    await close.click();
    await expect(page.locator("#sy-side")).toBeHidden();
    await expect(toggle).toBeFocused();
    expect(await pageOverflow(page)).toBeLessThanOrEqual(0);
  });

  test("slides without animation when the user prefers reduced motion", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    await openApp(page, "power", 390, 844);
    const dur = await page.evaluate(() => {
      const cs = getComputedStyle(document.querySelector("#sy-side")!);
      return { t: cs.transitionDuration, d: cs.transitionDelay };
    });
    expect(dur.t.split(",").every((v) => parseFloat(v) === 0), dur.t).toBe(true);
  });

  test("animates by default", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "no-preference" });
    await openApp(page, "power", 390, 844);
    const t = await page.evaluate(() => getComputedStyle(document.querySelector("#sy-side")!).transitionDuration);
    expect(t.split(",").some((v) => parseFloat(v) > 0), t).toBe(true);
  });

  test("is absent on a wide window and the sidebar stays in the layout", async ({ page }) => {
    for (const [w, h] of [[1024, 768], [1440, 900], [761, 800]]) {
      await openApp(page, "power", w, h);
      await expect(page.getByRole("button", { name: "Browser sidebar", exact: true })).toHaveCount(0);
      await expect(page.locator("#sy-side")).toBeVisible();
      await expect(page.locator(".sy-side-drawer-head")).toBeHidden();
      await expect(page.locator(".sy-side-backdrop")).toHaveCount(0);
      const side = await page.locator("#sy-side").boundingBox();
      const center = await page.locator(".sy-center").boundingBox();
      expect(side!.x).toBe(0);
      expect(center!.x).toBeGreaterThanOrEqual(side!.x + side!.width - 0.5);
    }
  });

  test("closes when the window grows past the breakpoint and the toggle goes away", async ({ page }) => {
    await openApp(page, "power", 390, 844);
    const toggle = page.getByRole("button", { name: "Browser sidebar", exact: true });
    await toggle.click();
    await expect(page.locator("#sy-side")).toBeVisible();
    await page.setViewportSize({ width: 1100, height: 800 });
    await expect(toggle).toHaveCount(0);
    await expect(page.locator(".sy-side-backdrop")).toHaveCount(0);
    await expect(page.locator("#sy-side")).not.toHaveClass(/sy-side--open/);
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.getByRole("button", { name: "Browser sidebar", exact: true })).toHaveAttribute("aria-expanded", "false");
    await expect(page.locator("#sy-side")).toBeHidden();
  });
});

test.describe("narrow windows: nothing leaves the window", () => {
  test.setTimeout(90_000);

  for (const [w, h] of [[390, 844], [320, 700], [360, 640]] as const) {
    test(`power mode fits ${w}x${h}`, async ({ page }) => {
      await openApp(page, "power", w, h);
      expect(await pageOverflow(page)).toBeLessThanOrEqual(0);
      const shell = await page.locator(".sy-shell").boundingBox();
      expect(shell!.width).toBeLessThanOrEqual(w + 0.5);
      const centre = await page.locator(".sy-center").boundingBox();
      expect(centre!.width).toBeGreaterThanOrEqual(w - 1);
      await expect(page.locator(".sy-rail")).toBeHidden();
      await page.getByRole("navigation", { name: "Workbench panes" }).getByRole("button", { name: "Chat" }).click();
      const rail = await page.locator(".sy-rail").boundingBox();
      expect(rail!.width).toBeGreaterThanOrEqual(w - 1);
      await expect(page.locator(".sy-center")).toBeHidden();
      await page.getByRole("navigation", { name: "Workbench panes" }).getByRole("button", { name: "Tabs" }).click();
      // The top bar controls all sit inside the window.
      const bar = await page.locator(".sy-topbar").evaluate((el) => {
        const out: string[] = [];
        for (const c of Array.from(el.querySelectorAll("button"))) {
          const r = c.getBoundingClientRect();
          if (r.width > 0 && (r.left < -0.5 || r.right > innerWidth + 0.5)) out.push(c.getAttribute("aria-label") || c.textContent || "?");
        }
        return out;
      });
      expect(bar).toEqual([]);
    });

    test(`zen mode fits ${w}x${h}: one pane at a time, chat as a pill`, async ({ page }) => {
      await openApp(page, "zen", w, h);
      expect(await pageOverflow(page)).toBeLessThanOrEqual(0);
      const left = await page.locator(".sy-zen-left").boundingBox();
      expect(left!.width).toBeGreaterThanOrEqual(w - 1);
      expect(left!.height).toBeGreaterThan(h * 0.45);
      await expect(page.locator(".sy-zen-right")).toBeHidden();
      await expect(page.locator(".sy-zen-divider")).toBeHidden();
      await page.getByRole("navigation", { name: "Zen panes" }).getByRole("button", { name: "Surface" }).click();
      const right = await page.locator(".sy-zen-right").boundingBox();
      expect(right!.width).toBeGreaterThanOrEqual(w - 1);
      expect(right!.height).toBeGreaterThan(h * 0.45);
      await expect(page.locator(".sy-zen-left")).toBeHidden();

      // Surface picker and the floating chrome stay inside the window.
      for (const sel of [".sy-zen-surf-pickbtn", ".sy-zen-chrome--top", ".sy-zen-chrome--bottom", ".sy-ws-wrap"]) {
        const b = await page.locator(sel).first().boundingBox();
        expect(b, sel).not.toBeNull();
        expect(b!.x, sel).toBeGreaterThanOrEqual(-0.5);
        expect(b!.x + b!.width, sel).toBeLessThanOrEqual(w + 0.5);
        expect(b!.y + b!.height, sel).toBeLessThanOrEqual(h + 0.5);
      }
      // The bottom chrome clears the surface picker.
      const pick = await page.locator(".sy-zen-surf-pickbtn").boundingBox();
      const chrome = await page.locator(".sy-zen-chrome--bottom").boundingBox();
      expect(chrome!.x).toBeGreaterThanOrEqual(pick!.x + pick!.width - 0.5);
      await page.getByRole("navigation", { name: "Zen panes" }).getByRole("button", { name: "Graph" }).click();

      // The chat box starts as a pill and opens to a full-width box.
      const pill = page.locator(".sy-zen-pill");
      await expect(pill).toBeVisible();
      await expect(page.locator(".sy-zen-chatbox")).toHaveCount(0);
      await pill.click();
      const box = page.locator(".sy-zen-chatbox");
      await expect(box).toBeVisible();
      const bb = await box.boundingBox();
      expect(bb!.x).toBeGreaterThanOrEqual(-0.5);
      expect(bb!.x + bb!.width).toBeLessThanOrEqual(w + 0.5);
      expect(bb!.y).toBeGreaterThanOrEqual(0);
      expect(bb!.y + bb!.height).toBeLessThanOrEqual(h + 0.5);
      expect(bb!.height).toBeLessThanOrEqual(h * 0.62 + 1);
      const resp = await page.locator(".sy-zen-chat-response").boundingBox();
      const input = await page.locator(".sy-zen-input").boundingBox();
      expect(input!.y).toBeGreaterThanOrEqual(resp!.y + resp!.height - 0.5);
      expect(input!.x + input!.width).toBeLessThanOrEqual(w + 0.5);
      expect(await pageOverflow(page)).toBeLessThanOrEqual(0);
    });
  }

  test("zen keeps the side-by-side panes and the divider on a wide window, and no pill", async ({ page }) => {
    await openApp(page, "zen", 1100, 800);
    const left = await page.locator(".sy-zen-left").boundingBox();
    const right = await page.locator(".sy-zen-right").boundingBox();
    expect(right!.x).toBeGreaterThanOrEqual(left!.x + left!.width - 0.5);
    expect(Math.abs(left!.height - right!.height)).toBeLessThan(1);
    await expect(page.locator(".sy-zen-divider")).toBeVisible();
    await expect(page.locator(".sy-zen-chatbox")).toBeVisible();
    await expect(page.locator(".sy-zen-pill")).toHaveCount(0);
  });

  test("zen Browser surface stacks its columns and scrolls down, not sideways", async ({ page }) => {
    for (const [w, h] of [[390, 844], [320, 700]] as const) {
      await openApp(page, "zen", w, h);
      await page.getByRole("navigation", { name: "Zen panes" }).getByRole("button", { name: "Surface" }).click();
      await page.locator(".sy-zen-surf-pickbtn").click();
      await page.locator(".sy-zen-surf-item", { hasText: "Browser" }).click();
      const browse = page.locator(".sy-zen-browse");
      await expect(browse).toBeVisible();
      const m = await browse.evaluate((el) => {
        const cols = Array.from(el.querySelectorAll<HTMLElement>(".sy-zen-browse-col")).map((c) => c.getBoundingClientRect());
        return { sw: el.scrollWidth, cw: el.clientWidth, sh: el.scrollHeight, ch: el.clientHeight, cols: cols.map((r) => ({ x: r.x, y: r.y, w: r.width, h: r.height })) };
      });
      expect(m.cols.length).toBeGreaterThanOrEqual(2);
      expect(m.sw).toBeLessThanOrEqual(m.cw);
      for (let k = 1; k < m.cols.length; k++) {
        expect(m.cols[k].y).toBeGreaterThanOrEqual(m.cols[k - 1].y + m.cols[k - 1].h - 0.5);
        expect(Math.abs(m.cols[k].x - m.cols[0].x)).toBeLessThan(1);
      }
      for (const c of m.cols) expect(c.w).toBeGreaterThanOrEqual(m.cw - 1);
      expect(m.sh).toBeGreaterThan(m.ch);
      expect(await pageOverflow(page)).toBeLessThanOrEqual(0);
    }
  });

  for (const [w, h] of [[390, 844], [320, 700]] as const) {
    test(`zen surfaces end above the chat pill at ${w}x${h}`, async ({ page }) => {
      await openApp(page, "zen", w, h);
      await page.getByRole("navigation", { name: "Zen panes" }).getByRole("button", { name: "Surface" }).click();
      const pill = await page.locator(".sy-zen-pill").boundingBox();
      const content = await page.locator(".sy-zen-surf-body").evaluate((el) => {
        const cs = getComputedStyle(el);
        return el.getBoundingClientRect().bottom - parseFloat(cs.paddingBottom);
      });
      expect(content).toBeLessThanOrEqual(pill!.y + 0.5);
    });
  }

  test("zen graph pane at 320px keeps its chips in a row below the search box", async ({ page }) => {
    await openApp(page, "zen", 320, 700);
    const left = await page.locator(".sy-zen-left").boundingBox();
    expect(left!.height).toBeGreaterThanOrEqual(700 * 0.38);
    const ctr = await page.locator(".sy-zen .graph-controls").boundingBox();
    const search = await page.locator(".sy-zen .graph-search").boundingBox();
    expect(ctr!.height).toBeLessThanOrEqual(40);
    expect(ctr!.y).toBeGreaterThanOrEqual(search!.y + search!.height);
    expect(ctr!.x + ctr!.width).toBeLessThanOrEqual(left!.x + left!.width + 0.5);
    await expect(page.locator(".sy-zen .sy-graph-count")).toBeHidden();
    const chrome = await page.locator(".sy-zen-chrome--bottom").boundingBox();
    const nav = await page.locator(".sy-zen .sy-mobile-nav").boundingBox();
    expect(chrome!.y + chrome!.height).toBeLessThanOrEqual(nav!.y + 0.5);
    expect(chrome!.x).toBeGreaterThanOrEqual(-0.5);
    expect(chrome!.x + chrome!.width).toBeLessThanOrEqual(320.5);
  });

  test("power rail at 320px leaves the thread room above the composer", async ({ page }) => {
    await openApp(page, "power", 320, 700);
    await page.getByRole("navigation", { name: "Workbench panes" }).getByRole("button", { name: "Chat" }).click();
    const stream = await page.locator(".sy-rail-stream").boundingBox();
    const input = await page.locator(".sy-rail-input-wrap").boundingBox();
    const rail = await page.locator(".sy-rail").boundingBox();
    expect(stream!.height).toBeGreaterThanOrEqual(60);
    expect(input!.height).toBeLessThanOrEqual(rail!.height * 0.6);
    expect(input!.y + input!.height).toBeLessThanOrEqual(700 + 0.5);
  });
});

test.describe("Intro deck on a phone", () => {
  test.setTimeout(240_000);

  for (const [w, h] of [[390, 844], [320, 700], [360, 640]] as const) {
    test(`every slide fits ${w}x${h} with no sideways overflow`, async ({ page }) => {
      await page.setViewportSize({ width: w, height: h });
      await page.goto("file://" + deckPath);
      await page.waitForFunction(() => typeof (window as unknown as { show?: unknown }).show === "function");
      const count = await page.evaluate(() => document.querySelectorAll(".slide").length);
      expect(count).toBeGreaterThan(20);
      const problems: string[] = [];
      for (let k = 0; k < count; k++) {
        await page.evaluate((n) => (window as unknown as { show: (n: number) => void }).show(n), k);
        const info = await page.evaluate(() => {
          const s = document.querySelector<HTMLElement>(".slide.active")!;
          const W = innerWidth;
          const off: string[] = [];
          for (const e of Array.from(s.querySelectorAll<HTMLElement>("*"))) {
            if (e.closest("svg") && e.tagName.toLowerCase() !== "svg") continue;
            const r = e.getBoundingClientRect();
            if (r.width <= 0 || (r.right <= W + 1 && r.left >= -1)) continue;
            let clipped = false;
            for (let a = e.parentElement; a && a !== s; a = a.parentElement) {
              const o = getComputedStyle(a).overflowX;
              if (o === "auto" || o === "scroll" || o === "hidden") {
                const ar = a.getBoundingClientRect();
                if (ar.right <= W + 1 && ar.left >= -1) { clipped = true; break; }
              }
            }
            if (!clipped) off.push(e.tagName + "." + (typeof e.className === "string" ? e.className : ""));
          }
          const cs = getComputedStyle(s);
          return {
            name: s.dataset.name || "",
            slideX: s.scrollWidth - s.clientWidth,
            pageX: document.documentElement.scrollWidth - W,
            tall: s.scrollHeight > s.clientHeight + 1,
            scrolls: cs.overflowY === "auto" || cs.overflowY === "scroll",
            off: off.slice(0, 3),
          };
        });
        if (info.slideX > 1 || info.pageX > 0 || info.off.length) problems.push(`#${k} ${info.name}: slideX ${info.slideX} pageX ${info.pageX} ${info.off.join(",")}`);
        if (info.tall && !info.scrolls) problems.push(`#${k} ${info.name}: taller than the window and not scrollable`);
      }
      expect(problems, problems.join("\n")).toEqual([]);
    });
  }

  for (const [w, h] of [[390, 844], [320, 700]] as const) {
    test(`the Power interface screenshot fits ${w}px and a tap zooms it`, async ({ page }) => {
      await page.setViewportSize({ width: w, height: h });
      await page.goto("file://" + deckPath);
      await page.waitForFunction(() => typeof (window as unknown as { show?: unknown }).show === "function");
      const idx = await page.evaluate(() => Array.from(document.querySelectorAll<HTMLElement>(".slide")).findIndex((s) => s.dataset.name === "Power interface"));
      expect(idx).toBeGreaterThan(0);
      await page.evaluate((n) => (window as unknown as { show: (n: number) => void }).show(n), idx);
      const body = page.locator(".slide.active .slide-body");
      const img = body.locator("img");
      const fit = await body.evaluate((el) => ({ sw: el.scrollWidth, cw: el.clientWidth, iw: el.querySelector("img")!.getBoundingClientRect().width }));
      expect(fit.sw).toBeLessThanOrEqual(fit.cw);
      expect(fit.iw).toBeLessThanOrEqual(fit.cw + 0.5);
      expect(fit.iw).toBeGreaterThan(w * 0.8);
      await expect(img).toHaveAttribute("role", "button");
      await img.click();
      await expect(body).toHaveClass(/zoomed/);
      await expect(img).toHaveAttribute("aria-pressed", "true");
      const z = await body.evaluate((el) => ({ sw: el.scrollWidth, cw: el.clientWidth, ox: getComputedStyle(el).overflowX }));
      expect(z.sw).toBeGreaterThan(z.cw);
      expect(z.ox).toBe("auto");
      expect(await pageOverflow(page)).toBeLessThanOrEqual(0);
      await img.press("Enter");
      await expect(body).not.toHaveClass(/zoomed/);
    });

    test(`slide content scrolls clear of the deck controls at ${w}x${h}`, async ({ page }) => {
      await page.setViewportSize({ width: w, height: h });
      await page.goto("file://" + deckPath);
      await page.waitForFunction(() => typeof (window as unknown as { show?: unknown }).show === "function");
      const count = await page.evaluate(() => document.querySelectorAll(".slide").length);
      const bad: string[] = [];
      for (let k = 0; k < count; k++) {
        await page.evaluate((n) => (window as unknown as { show: (n: number) => void }).show(n), k);
        const r = await page.evaluate(() => {
          const s = document.querySelector<HTMLElement>(".slide.active")!;
          s.scrollTop = s.scrollHeight;
          const top = Math.min(document.querySelector(".ctrls")!.getBoundingClientRect().top, document.querySelector(".theme-btn")!.getBoundingClientRect().top);
          let bottom = 0;
          for (const e of Array.from(s.querySelectorAll<HTMLElement>(".slide-body, .slide-head"))) bottom = Math.max(bottom, e.getBoundingClientRect().bottom);
          return { name: s.dataset.name || "", bottom, top };
        });
        if (r.bottom > r.top + 0.5) bad.push(`#${k} ${r.name}: content ends at ${r.bottom}, controls start at ${r.top}`);
      }
      expect(bad, bad.join("\n")).toEqual([]);
    });
  }

  test("keeps the fixed deck layout on a desktop window", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("file://" + deckPath);
    await page.waitForFunction(() => typeof (window as unknown as { show?: unknown }).show === "function");
    const m = await page.evaluate(() => {
      const s = document.querySelector<HTMLElement>(".slide.active")!;
      const body = s.querySelector<HTMLElement>(".slide-body")!;
      return { overflowY: getComputedStyle(s).overflowY, dir: getComputedStyle(body).flexDirection, display: getComputedStyle(s).display };
    });
    expect(m).toEqual({ overflowY: "visible", dir: "row", display: "flex" });
  });
});

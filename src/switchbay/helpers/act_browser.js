// Long-lived Act browser. One process per workspace, speaking one
// JSON object per line on stdin and stdout. Playwright is the pinned
// 1.65.1 install Switch Bay already put on disk; this file does not
// download anything. Page text is not written to stderr.
//
// Ceiling: a visible sign-in window and attaching to another Chrome
// profile are later steps. This process uses the workspace profile
// only, headless, with no extensions.

"use strict";

const fs = require("fs");
const path = require("path");
const readline = require("readline");

const playwrightPath = process.env.ACT_PLAYWRIGHT_MODULE || "";
const profileDir = process.env.ACT_PROFILE_DIR || "";
const downloadsDir = process.env.ACT_DOWNLOADS_DIR || "";

let playwright = null;
let context = null;
let active = null;
let refs = new Map();
let seq = 0;

function reply(id, body) {
  process.stdout.write(JSON.stringify({ id: id, ...body }) + "\n");
}

function fail(id, error) {
  reply(id, { ok: false, error: String(error || "act browser failed").slice(0, 300) });
}

function loadPlaywright() {
  if (playwright) return playwright;
  if (!playwrightPath) {
    throw new Error("Playwright 1.65.1 is not installed");
  }
  playwright = require(playwrightPath);
  return playwright;
}

function noteBrowserPid() {
  // Chromium is not in Node's process group. Record its pid so the
  // driver can stop it even after Node has gone.
  try {
    const browser = context && context.browser && context.browser();
    const proc = browser && typeof browser.process === "function" ? browser.process() : null;
    const pid = proc && proc.pid ? String(proc.pid) : "";
    if (pid && profileDir) fs.writeFileSync(path.join(profileDir, "browser.pid"), pid);
  } catch (_err) { /* no pid yet */ }
}

async function ensureContext() {
  if (context) return context;
  if (!profileDir) throw new Error("Act profile directory is not set");
  const pw = loadPlaywright();
  const chromium = pw.chromium;
  if (!chromium || typeof chromium.launchPersistentContext !== "function") {
    throw new Error("Playwright 1.65.1 chromium is not available");
  }
  fs.mkdirSync(profileDir, { recursive: true });
  if (downloadsDir) fs.mkdirSync(downloadsDir, { recursive: true });
  context = await chromium.launchPersistentContext(profileDir, {
    headless: true,
    acceptDownloads: true,
    downloadsPath: downloadsDir || undefined,
    args: ["--disable-extensions"],
  });
  noteBrowserPid();
  const pages = context.pages();
  active = pages.length ? pages[0] : await context.newPage();
  return context;
}

function pageUrl(current) {
  try { return current && typeof current.url === "function" ? current.url() : ""; }
  catch (_err) { return ""; }
}

async function settledUrl(current) {
  // A javascript: link changes the page after click() returns.
  const before = pageUrl(current);
  try {
    if (current && typeof current.waitForURL === "function" && before) {
      await current.waitForURL((url) => String(url) !== before, { timeout: 800 });
    }
  } catch (_err) { /* the page stayed */ }
  return pageUrl(current);
}

async function leavePage(current) {
  // The tab is on Switch Bay itself. A blank page cannot click Approve.
  if (current && typeof current.goto === "function") {
    try { await current.goto("about:blank"); } catch (_err) { /* already closing */ }
  }
  return { ok: true, url: "about:blank" };
}

function page() {
  if (active && !active.isClosed()) return active;
  const pages = context.pages().filter((p) => !p.isClosed());
  active = pages.length ? pages[0] : null;
  return active;
}

const PASSWORD_NAME = /password|passwd|passcode/i;

function assignSiblings(nodes) {
  const seen = Object.create(null);
  for (const node of nodes) {
    const key = node.role + "\0" + node.name;
    const n = seen[key] || 0;
    node.sibling = n;
    seen[key] = n + 1;
  }
  return nodes;
}

function nodeFromAria(role, name, depth, extra) {
  seq += 1;
  const password = PASSWORD_NAME.test(name) || !!(extra && extra.password);
  return {
    ref: "e" + seq,
    role: role,
    name: name,
    depth: depth,
    sibling: 0,
    password: password,
    value: password ? "" : (extra && extra.value) || "",
    submit: !!(extra && extra.submit),
    popup: !!(extra && extra.popup),
    href: (extra && extra.href) || "",
    frame: (extra && extra.frame) || "",
    form: (extra && extra.form) || "",
  };
}

function resolveHref(href, pageUrl) {
  const text = String(href || "").trim().replace(/^["']|["']$/g, "");
  if (!text) return "";
  try {
    return new URL(text, pageUrl || "https://invalid.local/").href;
  } catch (_err) {
    return text;
  }
}

// Playwright 1.65.1 aria snapshots put a link's destination on the next
// line: `  - /url: https://example.test/checkout`.
function unquote(text) {
  const raw = String(text || "").trim();
  const quoted = /^"(.*)"$/.exec(raw);
  return quoted ? quoted[1] : raw;
}

function parseAriaYaml(yaml, pageUrl) {
  const nodes = [];
  seq = 0;
  const lines = String(yaml || "").split(/\n/);
  for (const line of lines) {
    const urlLine = /^\s*-\s+\/url:\s*(.+)$/.exec(line);
    if (urlLine) {
      if (nodes.length) nodes[nodes.length - 1].href = resolveHref(urlLine[1], pageUrl);
      continue;
    }
    // `- paragraph: next clicked`, `- textbox "Email": a@b.c`, `- link "Elsewhere":`
    const match = /^(\s*)-\s+([A-Za-z][\w-]*)(?:\s+"([^"]*)")?\s*(?::\s*(.*))?$/.exec(line);
    if (!match) continue;
    const depth = Math.floor(match[1].length / 2);
    const role = match[2].toLowerCase();
    let name = match[3] || "";
    const inline = unquote(match[4] || "");
    let value = "";
    if (name && inline) value = inline;
    else if (!name && inline) name = inline;
    if (!name && !value) continue;
    nodes.push(nodeFromAria(role, name, depth, {
      value: value,
      password: PASSWORD_NAME.test(name),
    }));
  }
  return assignSiblings(nodes);
}

function controlFacts(el) {
  const form = el && el.form;
  const type = String((el && el.type) || "");
  let href = "";
  try {
    const anchor = el && el.closest ? el.closest("a") : null;
    href = (anchor && anchor.href) || "";
  } catch (_err) {
    href = "";
  }
  let frame = "";
  try {
    const doc = el && el.ownerDocument;
    frame = (doc && doc.defaultView && doc.defaultView.location && doc.defaultView.location.href) || "";
  } catch (_err) {
    frame = "cross-origin";
  }
  return {
    form: form ? (form.getAttribute("name") || form.id || "form") : "",
    type: type,
    // A button with no type defaults to submit. `el.type` reports that;
    // the missing attribute does not.
    submit: !!(form && (type === "submit" || type === "image")),
    href: href,
    password: type === "password",
    frame: frame,
    popup: (el && el.getAttribute && el.getAttribute("aria-haspopup")) || "",
  };
}

async function passwordLabels(current) {
  const labels = new Set();
  try {
    const loc = current.locator("input[type='password']");
    const count = await loc.count();
    for (let i = 0; i < count; i += 1) {
      const item = loc.nth(i);
      let accessible = "";
      if (typeof item.evaluate === "function") {
        accessible = await item.evaluate((el) => {
          const aria = el.getAttribute("aria-label");
          if (aria) return aria;
          if (el.labels && el.labels.length) return el.labels[0].innerText || "";
          return el.getAttribute("name") || "";
        });
      }
      const nameAttr = typeof item.getAttribute === "function" ? await item.getAttribute("name") : "";
      const aria = typeof item.getAttribute === "function" ? await item.getAttribute("aria-label") : "";
      for (const part of [accessible, nameAttr, aria]) {
        const key = String(part || "").trim().toLowerCase();
        if (key) labels.add(key);
      }
    }
  } catch (_err) {
    // A page without the locator API (a test stub) just skips this.
  }
  return labels;
}

function maskPasswords(nodes, labels) {
  for (const node of nodes) {
    const key = String(node.name || "").trim().toLowerCase();
    if (node.password || labels.has(key) || PASSWORD_NAME.test(node.name || "")) {
      node.password = true;
      node.value = "";
    }
  }
  return nodes;
}

async function snapshot(current, depth) {
  seq = 0;
  let nodes = [];
  let pageUrl = "";
  try { pageUrl = typeof current.url === "function" ? current.url() : ""; } catch (_err) { pageUrl = ""; }
  if (typeof current.locator === "function") {
    const yaml = await current.locator("body").ariaSnapshot();
    nodes = parseAriaYaml(yaml, pageUrl);
  }
  const labels = await passwordLabels(current);
  maskPasswords(nodes, labels);
  const cap = depth && depth > 0 ? depth : 8;
  const limited = nodes.filter((node) => node.depth < cap).slice(0, 400);
  refs = new Map();
  for (const node of limited) refs.set(node.ref, node);
  let url = "";
  let title = "";
  try { url = typeof current.url === "function" ? current.url() : ""; } catch (_err) { url = ""; }
  try { title = typeof current.title === "function" ? await current.title() : ""; } catch (_err) { title = ""; }
  return { ok: true, url: url, title: title, tree: limited };
}

async function inspect(current, ref) {
  const known = refs.get(ref) || null;
  if (!known) return { ok: false, error: "ref is not in the latest snapshot" };
  const info = { ...known };
  if (typeof current.locator !== "function") return { ok: true, target: info };
  try {
    const loc = current.getByRole
      ? current.getByRole(known.role, { name: known.name }).nth(known.sibling)
      : null;
    if (loc && typeof loc.evaluate === "function") {
      const extra = await loc.evaluate(controlFacts);
      if (extra.form) info.form = extra.form;
      if (extra.password) {
        info.password = true;
        info.value = "";
      }
      if (extra.submit) info.submit = true;
      if (extra.href) info.href = extra.href;
      if (extra.frame) info.frame = extra.frame;
      if (extra.popup) info.popup = true;
    }
  } catch (_err) {
    // The snapshot fields still stand when the element cannot be resolved.
  }
  return { ok: true, target: info };
}

function locatorFor(current, ref) {
  const known = refs.get(ref);
  if (!known) return null;
  if (typeof current.getByRole === "function") {
    return current.getByRole(known.role, { name: known.name }).nth(known.sibling || 0);
  }
  return null;
}

async function act(current, payload) {
  const verb = String(payload.verb || "");
  const ref = String(payload.ref || "");
  if (verb === "navigate") {
    const url = String(payload.url || "");
    if (!/^https?:\/\//i.test(url)) {
      return { ok: false, error: "navigation must be an http or https URL" };
    }
    await current.goto(url, { waitUntil: "domcontentloaded", timeout: 20000 });
    return { ok: true, url: pageUrl(current) };
  }
  if (verb === "scroll") {
    const dy = Number(payload.dy) || 400;
    if (typeof current.mouse === "object" && current.mouse && current.mouse.wheel) {
      await current.mouse.wheel(0, dy);
    } else if (typeof current.evaluate === "function") {
      await current.evaluate((delta) => { window.scrollBy(0, delta); }, dy);
    }
    return { ok: true };
  }
  if (verb === "hover" && ref) {
    const loc = locatorFor(current, ref);
    if (!loc) return { ok: false, error: "ref is not in the latest snapshot" };
    await loc.hover({ timeout: 5000 });
    return { ok: true };
  }
  if (verb === "press") {
    const key = String(payload.key || "");
    if (!key) return { ok: false, error: "press needs a key" };
    await current.keyboard.press(key);
    return { ok: true };
  }
  if (verb === "wait_for" || verb === "wait") {
    const ms = Math.min(Math.max(Number(payload.ms) || 0, 0), 5000);
    if (payload.text && typeof current.getByText === "function") {
      await current.getByText(String(payload.text)).first().waitFor({ timeout: 5000 });
    } else if (ms) {
      await new Promise((resolve) => setTimeout(resolve, ms));
    }
    return { ok: true };
  }
  const loc = ref ? locatorFor(current, ref) : null;
  if ((verb === "click" || verb === "type" || verb === "select" || verb === "upload" || verb === "focus") && ref && !loc) {
    return { ok: false, error: "ref is not in the latest snapshot" };
  }
  if (verb === "click" && !ref && payload.x != null && payload.y != null) {
    await current.mouse.click(Number(payload.x), Number(payload.y));
    return { ok: true, rung: "pixels" };
  }
  if (verb === "click") {
    await loc.click({ timeout: 5000 });
    return { ok: true };
  }
  if (verb === "type") {
    const text = String(payload.text || "");
    if (typeof loc.fill === "function") await loc.fill(text, { timeout: 5000 });
    else await loc.type(text);
    return { ok: true };
  }
  if (verb === "focus") {
    await loc.focus();
    return { ok: true };
  }
  if (verb === "select") {
    await loc.selectOption(String(payload.value || payload.text || ""));
    return { ok: true };
  }
  if (verb === "upload") {
    const files = Array.isArray(payload.files) ? payload.files.map(String) : [];
    await loc.setInputFiles(files);
    return { ok: true };
  }
  return { ok: false, error: "unsupported verb" };
}

async function tabs(payload) {
  await ensureContext();
  const action = String(payload.action || "list");
  if (action === "list") {
    return {
      ok: true,
      tabs: context.pages().filter((p) => !p.isClosed()).map((p, i) => ({
        index: i,
        url: typeof p.url === "function" ? p.url() : "",
        active: p === active,
      })),
    };
  }
  if (action === "open") {
    const created = await context.newPage();
    active = created;
    if (payload.url) {
      const opened = await act(created, { verb: "navigate", url: payload.url });
      if (!opened.ok) return opened;
      return { ok: true, url: pageUrl(created) };
    }
    return { ok: true, url: pageUrl(created) };
  }
  if (action === "switch") {
    const pages = context.pages().filter((p) => !p.isClosed());
    const index = Number(payload.index);
    if (!pages[index]) return { ok: false, error: "no tab at that index" };
    active = pages[index];
    if (typeof active.bringToFront === "function") await active.bringToFront();
    return { ok: true };
  }
  if (action === "close") {
    const pages = context.pages().filter((p) => !p.isClosed());
    const index = Number(payload.index);
    const target = pages[index];
    if (!target) return { ok: false, error: "no tab at that index" };
    await target.close();
    if (active === target) active = null;
    return { ok: true };
  }
  return { ok: false, error: "unsupported tab action" };
}

async function screenshot(current, dest) {
  if (!dest || typeof current.screenshot !== "function") return "";
  await current.screenshot({ path: dest, type: "png" });
  return dest;
}

async function handle(msg) {
  const id = msg.id;
  const op = String(msg.op || "");
  if (op === "stop") {
    if (context) {
      try { await context.close(); } catch (_err) { /* already closing */ }
      context = null;
      active = null;
    }
    try {
      if (profileDir) fs.unlinkSync(path.join(profileDir, "browser.pid"));
    } catch (_err) { /* already gone */ }
    reply(id, { ok: true });
    return "stop";
  }
  await ensureContext();
  const current = page();
  if (!current && op !== "tabs") {
    fail(id, "no browser tab");
    return "";
  }
  if (op === "url") {
    reply(id, { ok: true, url: pageUrl(current) });
    return "";
  }
  if (op === "leave") {
    reply(id, await leavePage(current));
    return "";
  }
  if (op === "hit") {
    let found = { found: false };
    if (typeof current.evaluate === "function") {
      found = await current.evaluate((pt) => {
        const el = document.elementFromPoint(pt.x, pt.y);
        if (!el) return { found: false };
        const frameEl = el.tagName === "IFRAME" ? el : (el.closest ? el.closest("iframe") : null);
        return {
          found: true,
          tag: el.tagName || "",
          src: (frameEl && frameEl.src) || "",
          name: el.getAttribute("aria-label") || el.getAttribute("title") || "",
        };
      }, { x: Number(msg.x), y: Number(msg.y) });
    }
    reply(id, { ok: true, ...(found || { found: false }) });
    return "";
  }
  if (op === "snapshot") {
    const shot = await snapshot(current, Number(msg.depth) || 0);
    if (msg.screenshot_path) shot.screenshot_path = await screenshot(current, msg.screenshot_path);
    reply(id, shot);
    return "";
  }
  if (op === "inspect") {
    reply(id, await inspect(current, String(msg.ref || "")));
    return "";
  }
  if (op === "act") {
    const result = await act(current, msg);
    if (result && typeof result === "object" && result.ok !== false) {
      const verb = String(msg.verb || "");
      const currentPage = page() || current;
      // goto already waited for a redirect. A click can navigate afterwards.
      result.url = verb === "click" ? await settledUrl(currentPage) : (result.url || pageUrl(currentPage));
    }
    if (result.ok && msg.screenshot_path) {
      result.screenshot_path = await screenshot(current, msg.screenshot_path);
    }
    reply(id, result);
    return "";
  }
  if (op === "tabs") {
    reply(id, await tabs(msg));
    return "";
  }
  fail(id, "unknown op");
  return "";
}

async function main() {
  const rl = readline.createInterface({ input: process.stdin });
  for await (const line of rl) {
    const text = String(line || "").trim();
    if (!text) continue;
    let msg;
    try {
      msg = JSON.parse(text);
    } catch (_err) {
      reply(null, { ok: false, error: "malformed json" });
      continue;
    }
    try {
      const done = await handle(msg);
      if (done === "stop") break;
    } catch (err) {
      fail(msg.id, err && err.message ? err.message : err);
    }
  }
  if (context) {
    try { await context.close(); } catch (_err) { /* process is exiting */ }
  }
}

if (require.main === module) {
  main().catch((err) => {
    process.stderr.write(String(err && err.message ? err.message : err) + "\n");
    process.exit(1);
  });
}

module.exports = { parseAriaYaml, controlFacts, resolveHref };

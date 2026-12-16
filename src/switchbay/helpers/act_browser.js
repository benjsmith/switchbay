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
  const pages = context.pages();
  active = pages.length ? pages[0] : await context.newPage();
  return context;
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

function parseAriaYaml(yaml) {
  const nodes = [];
  seq = 0;
  const lines = String(yaml || "").split(/\n/);
  for (const line of lines) {
    const match = /^(\s*)-\s+([A-Za-z][\w-]*)(?:\s+"([^"]*)")?(.*)$/.exec(line);
    if (!match) continue;
    const depth = Math.floor(match[1].length / 2);
    const role = match[2].toLowerCase();
    const name = match[3] || "";
    const rest = match[4] || "";
    if (role === "text" && !name) continue;
    nodes.push(nodeFromAria(role, name, depth, {
      password: /password/i.test(rest),
      submit: role === "button" && /submit/i.test(rest + " " + name),
      popup: /haspopup/i.test(rest),
    }));
  }
  return assignSiblings(nodes);
}

function flattenAccessibility(node, depth, out) {
  if (!node || typeof node !== "object") return;
  const role = String(node.role || "").toLowerCase();
  const name = String(node.name || "");
  if (role && role !== "none" && role !== "generic") {
    const password = !!(node.password) || PASSWORD_NAME.test(name);
    out.push(nodeFromAria(role, name, depth, {
      password: password,
      value: password ? "" : (typeof node.value === "string" ? node.value : ""),
      submit: !!(node.submit),
      popup: !!(node.popup) || node.haspopup === true,
      href: typeof node.url === "string" ? node.url : "",
      frame: typeof node.frame === "string" ? node.frame : "",
      form: typeof node.form === "string" ? node.form : "",
    }));
  }
  const children = Array.isArray(node.children) ? node.children : [];
  for (const child of children) flattenAccessibility(child, depth + 1, out);
}

async function passwordNameSet(current) {
  const names = new Set();
  try {
    const loc = current.locator("input[type='password']");
    const count = await loc.count();
    for (let i = 0; i < count; i += 1) {
      const item = loc.nth(i);
      const aria = await item.getAttribute("aria-label");
      const labelled = await item.getAttribute("name");
      if (aria) names.add(aria);
      if (labelled) names.add(labelled);
    }
  } catch (_err) {
    // A page without the locator API (a test stub) just skips this.
  }
  return names;
}

function maskPasswords(nodes, names) {
  for (const node of nodes) {
    if (node.password || names.has(node.name) || PASSWORD_NAME.test(node.name)) {
      node.password = true;
      node.value = "";
    }
  }
  return nodes;
}

async function snapshot(current, depth) {
  seq = 0;
  let nodes = [];
  if (current.accessibility && typeof current.accessibility.snapshot === "function") {
    const tree = await current.accessibility.snapshot({ interestingOnly: false });
    flattenAccessibility(tree, 0, nodes);
    nodes = assignSiblings(nodes);
  } else if (typeof current.locator === "function") {
    const yaml = await current.locator("body").ariaSnapshot();
    nodes = parseAriaYaml(yaml);
  }
  const names = await passwordNameSet(current);
  maskPasswords(nodes, names);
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
      const extra = await loc.evaluate((el) => {
        const form = el.form;
        const doc = el.ownerDocument;
        let frame = "";
        try {
          frame = (doc && doc.defaultView && doc.defaultView.location && doc.defaultView.location.href) || "";
        } catch (_err) {
          frame = "cross-origin";
        }
        return {
          form: form ? (form.getAttribute("name") || form.id || "") : "",
          type: el.getAttribute("type") || "",
          frame: frame,
          popup: el.getAttribute("aria-haspopup") || "",
        };
      });
      if (extra.form) info.form = extra.form;
      if (extra.type === "password" || extra.type === "submit") {
        if (extra.type === "password") {
          info.password = true;
          info.value = "";
        }
        if (extra.type === "submit") info.submit = true;
      }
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
    return { ok: true };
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
    }
    return { ok: true };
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
    reply(id, { ok: true });
    return "stop";
  }
  await ensureContext();
  const current = page();
  if (!current && op !== "tabs") {
    fail(id, "no browser tab");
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

main().catch((err) => {
  process.stderr.write(String(err && err.message ? err.message : err) + "\n");
  process.exit(1);
});

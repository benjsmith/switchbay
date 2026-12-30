import assert from "node:assert/strict";
import { test } from "node:test";
import { loadCssWhenReady } from "./ceEmbedBootstrap.ts";

class FakeStyle {
  dataset: Record<string, string> = {};
  textContent = "";
  remove() {}
}

function installDom() {
  const nodes: FakeStyle[] = [];
  (globalThis as { document?: unknown }).document = {
    querySelector: (selector: string) => {
      if (selector.includes("data-sy-ce-embed-css")) {
        return nodes[0] ?? null;
      }
      return null;
    },
    createElement: () => {
      const style = new FakeStyle();
      nodes.push(style);
      return style;
    },
    head: { appendChild: () => {} },
    documentElement: { getAttribute: () => "dark" },
  };
  (globalThis as { window?: unknown }).window = globalThis;
  return nodes;
}

test("loadCssWhenReady rejects a JSON stylesheet response", async () => {
  installDom();
  (globalThis as { fetch?: unknown }).fetch = async () => ({
    ok: true,
    headers: { get: () => "application/json" },
    text: async () => '{"error":"embed upstream unreachable"}',
  });
  await assert.rejects(
    () => loadCssWhenReady("/embed/ce/static/main.css"),
    /not CSS/,
  );
});

test("loadCssWhenReady injects the validated CSS text", async () => {
  const nodes = installDom();
  let fetches = 0;
  (globalThis as { fetch?: unknown }).fetch = async () => {
    fetches += 1;
    return {
      ok: true,
      headers: { get: () => "text/css" },
      text: async () => ".type-group-header { display: flex; }",
    };
  };
  const style = await loadCssWhenReady("/embed/ce/static/main.css");
  assert.equal(style.dataset.syCeEmbedCssOk, "1");
  assert.match(style.textContent, /display: flex/);
  assert.equal(fetches, 1);
  assert.equal(nodes.length, 1);
});

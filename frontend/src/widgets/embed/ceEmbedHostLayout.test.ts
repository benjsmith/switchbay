import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import {
  CE_EMBED_CSS_ATTR,
  CE_EMBED_HOST_CLASS,
  ceEmbedStylesheetPresent,
  lockCeEmbedHost,
  releaseCeEmbedHost,
} from "./ceEmbedHostLayout.ts";

type FakeEl = {
  dataset: Record<string, string>;
  classList: {
    add: (...c: string[]) => void;
    remove: (...c: string[]) => void;
    contains: (c: string) => boolean;
  };
};

function fakeDoc(opts: { css?: boolean } = {}): Document {
  const classes = new Set<string>();
  const html: FakeEl = {
    dataset: {},
    classList: {
      add: () => {},
      remove: () => {},
      contains: () => false,
    },
  };
  const body: FakeEl = {
    dataset: {},
    classList: {
      add: (...c: string[]) => { for (const x of c) classes.add(x); },
      remove: (...c: string[]) => { for (const x of c) classes.delete(x); },
      contains: (c: string) => classes.has(c),
    },
  };
  return {
    documentElement: html,
    body,
    querySelector: (sel: string) => {
      if (opts.css && (sel === `[${CE_EMBED_CSS_ATTR}]` || sel === `link[${CE_EMBED_CSS_ATTR}]`)) return {};
      return null;
    },
  } as unknown as Document;
}

test("lockCeEmbedHost marks the document and adds the host class", () => {
  const doc = fakeDoc();
  lockCeEmbedHost(doc);
  assert.equal(doc.documentElement.dataset.syHost, "1");
  assert.equal(doc.body.classList.contains(CE_EMBED_HOST_CLASS), true);
});

test("releaseCeEmbedHost keeps the lock while CE CSS is still linked", () => {
  const doc = fakeDoc({ css: true });
  lockCeEmbedHost(doc);
  releaseCeEmbedHost(doc);
  assert.equal(ceEmbedStylesheetPresent(doc), true);
  assert.equal(
    doc.body.classList.contains(CE_EMBED_HOST_CLASS),
    true,
    "dropping the host class while CE body{display:flex} is linked collapses the shell",
  );
});

test("releaseCeEmbedHost removes the lock only after CE CSS is gone", () => {
  const doc = fakeDoc({ css: false });
  lockCeEmbedHost(doc);
  doc.body.classList.add("hosted");
  releaseCeEmbedHost(doc);
  assert.equal(doc.body.classList.contains(CE_EMBED_HOST_CLASS), false);
  assert.equal(doc.body.classList.contains("hosted"), false);
});

test("host CSS pins body display and #root width against CE flex leak", () => {
  const css = readFileSync(
    join(dirname(fileURLToPath(import.meta.url)), "../../index.css"),
    "utf8",
  );
  assert.match(css, /html,\s*body,\s*#root\s*\{[^}]*width:\s*100%/);
  assert.match(css, /html body\s*\{[^}]*display:\s*block\s*!important/);
  assert.match(css, /\.sy-shell\s*\{[^}]*width:\s*100%/);
  assert.match(css, /\.sy-zen\s*\{[^}]*width:\s*100%/);
});

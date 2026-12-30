import assert from "node:assert/strict";
import { test } from "node:test";
import {
  clearHtmlDeckOpen,
  getLastHtmlDeckOpen,
  htmlDeckFrameKey,
  htmlDeckSrc,
  notifyHtmlDeckOpen,
} from "./htmlDeckOpen.ts";

test("rewriting the same slideshow slug refreshes revision, key, and ?v=", () => {
  const listeners: Array<(ev: { detail: { slug: string; title: string; revision: string } }) => void> = [];
  (globalThis as { window?: unknown }).window = {
    dispatchEvent: (ev: { detail: { slug: string; title: string; revision: string } }) => {
      for (const fn of listeners) fn(ev);
      return true;
    },
  };
  (globalThis as { CustomEvent?: unknown }).CustomEvent = class {
    detail: unknown;
    constructor(_name: string, init: { detail: unknown }) {
      this.detail = init.detail;
    }
  };

  clearHtmlDeckOpen();
  notifyHtmlDeckOpen("quarterly", "Old title", "rev-1");
  const first = getLastHtmlDeckOpen();
  assert.ok(first);
  assert.equal(htmlDeckSrc(first), "/api/slideshows/quarterly/index.html?v=rev-1");
  assert.equal(htmlDeckFrameKey(first), "quarterly:rev-1");

  notifyHtmlDeckOpen("quarterly", "New title", "rev-2");
  const second = getLastHtmlDeckOpen();
  assert.ok(second);
  assert.equal(second.title, "New title");
  assert.equal(second.revision, "rev-2");
  assert.equal(htmlDeckSrc(second), "/api/slideshows/quarterly/index.html?v=rev-2");
  assert.equal(htmlDeckFrameKey(second), "quarterly:rev-2");
  assert.notEqual(htmlDeckSrc(first), htmlDeckSrc(second));
  assert.notEqual(htmlDeckFrameKey(first), htmlDeckFrameKey(second));
});

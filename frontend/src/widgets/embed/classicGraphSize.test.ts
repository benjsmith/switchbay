import assert from "node:assert/strict";
import { test } from "node:test";
import { fitAtlasIfReady, remeasureClassicGraph } from "./classicGraphSize.ts";

class FakeSvg {
  width = 0;
  height = 0;
  getBoundingClientRect() {
    return { width: this.width, height: this.height };
  }
}

function installDom(svg: FakeSvg | null) {
  let resized = 0;
  (globalThis as { SVGElement?: unknown }).SVGElement = FakeSvg;
  (globalThis as { window?: unknown }).window = {
    dispatchEvent: () => {
      resized += 1;
      return true;
    },
  };
  const root = {
    querySelector: (selector: string) => (selector === "#graph svg" ? svg : null),
  };
  return {
    root,
    resized: () => resized,
  };
}

test("remeasureClassicGraph does not dispatch resize while the graph svg is unlaid", () => {
  const svg = new FakeSvg();
  const dom = installDom(svg);
  assert.equal(remeasureClassicGraph(dom.root as unknown as ParentNode), false);
  assert.equal(dom.resized(), 0);
});

test("remeasureClassicGraph dispatches resize when the graph svg is laid out", () => {
  const svg = new FakeSvg();
  svg.width = 800;
  svg.height = 600;
  const dom = installDom(svg);
  assert.equal(remeasureClassicGraph(dom.root as unknown as ParentNode), true);
  assert.equal(dom.resized(), 1);
});

test("fitAtlasIfReady waits for the mounted canvas and a non-zero host box", () => {
  let fits = 0;
  const viewer = { fitToContent: () => { fits += 1; } };
  const host = {
    width: 0,
    height: 0,
    mounted: false,
    getBoundingClientRect() {
      return { width: this.width, height: this.height };
    },
    querySelector(selector: string) {
      return selector === "#graph" && this.mounted ? {} : null;
    },
  };
  assert.equal(fitAtlasIfReady(host, viewer), false);
  host.mounted = true;
  assert.equal(fitAtlasIfReady(host, viewer), false);
  host.width = 780;
  host.height = 826;
  assert.equal(fitAtlasIfReady(host, undefined), false);
  assert.equal(fitAtlasIfReady(host, viewer), true);
  assert.equal(fits, 1);
});

import assert from "node:assert/strict";
import { test } from "node:test";
import { applyTypePalette } from "./applyTypePalette.ts";

test("theme switch reapplies extra type colours from the same graph payload", () => {
  const props = new Map<string, string>();
  const root = {
    style: {
      setProperty(name: string, value: string) { props.set(name, value); },
    },
  };
  (globalThis as { document?: unknown }).document = { documentElement: root };
  const data = {
    paletteLight: { instrument: "#112233" },
    paletteDark: { instrument: "#aabbcc" },
  };
  applyTypePalette(data, "light");
  assert.equal(props.get("--type-instrument"), "#112233");
  applyTypePalette(data, "dark");
  assert.equal(props.get("--type-instrument"), "#aabbcc");
});

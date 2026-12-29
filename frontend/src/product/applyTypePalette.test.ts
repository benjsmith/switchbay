import assert from "node:assert/strict";
import { test } from "node:test";
import { applyTypePalette, themePaletteOf } from "./applyTypePalette.ts";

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

test("classic graph palette follows the theme instead of the fallback swatch", () => {
  const props = new Map<string, string>();
  const root = {
    style: {
      setProperty(name: string, value: string) { props.set(name, value); },
    },
  };
  (globalThis as { document?: unknown }).document = { documentElement: root };
  const data = {
    palette: { character: "#b6358b" },
    paletteLight: { character: "#992974" },
    paletteDark: { character: "#d666b1" },
  };
  applyTypePalette(data, "light");
  assert.equal(data.palette.character, "#992974");
  assert.equal(themePaletteOf(data, "light").character, "#992974");
  applyTypePalette(data, "dark");
  assert.equal(data.palette.character, "#d666b1");
  assert.equal(props.get("--type-character"), "#d666b1");
});

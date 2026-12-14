// Node tests for the schemas the Pi pack takes from the tool registry.
// Run: node --experimental-strip-types --test src/switchbay/kernel/pi_packages/curator/shared_schemas.test.ts
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { loadSharedTools } from "./shared_schemas.ts";

type Schema = {
  type?: string;
  description?: string;
  required?: string[];
  properties?: Record<string, Schema>;
  additionalProperties?: Schema;
  items?: Schema;
};

const byName = () => Object.fromEntries(loadSharedTools().map((t) => [t.name, t]));

test("the shared tools are the four the Pi pack does not describe itself", () => {
  assert.deepEqual(Object.keys(byName()).sort(), ["create_slideshow", "find_wiki_pages", "list_wiki_pages", "save_plot"]);
});

test("a slide can carry every field create_slideshow asks a deck to use", () => {
  const params = byName().create_slideshow.parameters as Schema;
  assert.deepEqual(params.required, ["title", "slides"]);
  const slide = params.properties?.slides?.items;
  assert.deepEqual(slide?.required, ["heading"]);
  for (const field of ["quote", "quote_from", "attr", "stats", "chart", "chart_title", "cards", "table", "wiki_table", "steps", "left", "right", "cite"]) {
    assert.ok(slide?.properties?.[field], "slide field " + field);
  }
});

test("save_plot needs a name and takes the spec as an object", () => {
  const params = byName().save_plot.parameters as Schema;
  assert.deepEqual([...(params.required ?? [])].sort(), ["name", "spec"]);
  assert.equal(params.properties?.spec?.type, "object");
  assert.equal(params.properties?.name?.type, "string");
});

test("list_wiki_pages can be paged and filtered", () => {
  const props = (byName().list_wiki_pages.parameters as Schema).properties ?? {};
  assert.equal(props.limit?.type, "integer");
  assert.equal(props.offset?.type, "integer");
  assert.equal(props.type?.type, "string");
});

test("find_wiki_pages filters on property values, takes no required field and can be paged", () => {
  const tool = byName().find_wiki_pages;
  const params = tool.parameters as Schema;
  assert.equal(params.required, undefined);
  assert.equal(params.properties?.where?.type, "object");
  assert.equal(params.properties?.where?.additionalProperties?.type, "string");
  for (const field of ["text", "path_prefix"]) assert.equal(params.properties?.[field]?.type, "string");
  for (const field of ["limit", "offset"]) assert.equal(params.properties?.[field]?.type, "integer");
  assert.match(tool.description, /total/);
});

test("a slide's cite field says to use a wiki-relative slug", () => {
  const slide = (byName().create_slideshow.parameters as Schema).properties?.slides?.items;
  assert.match(slide?.properties?.cite?.description ?? "", /wiki-relative slug .*concepts\/x/);
});

test("a malformed schema file stops the pack with the tool's name", () => {
  const dir = mkdtempSync(join(tmpdir(), "shared-schemas-"));
  const bad = join(dir, "bad.json");
  writeFileSync(bad, JSON.stringify({ save_plot: { description: "x" } }));
  assert.throws(() => loadSharedTools(bad), /save_plot needs a description and a parameters object/);
  const list = join(dir, "list.json");
  writeFileSync(list, "[]");
  assert.throws(() => loadSharedTools(list), /must hold an object of tools/);
});

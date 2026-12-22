import assert from "node:assert/strict";
import test from "node:test";
import { promptsAutocomplete, type PromptsCatalogue } from "./savedPrompts.ts";

const catalogue: PromptsCatalogue = {
  sections: [
    {
      name: "help",
      prompts: [
        { name: "agents", description: "Agents and tools", vars: [] },
        { name: "sharing", description: "Thread sharing", vars: [] },
      ],
    },
    {
      name: "deck",
      prompts: [
        {
          name: "latest",
          description: "Project update deck",
          vars: ["PROJECT", "PERIOD_START", "PERIOD_END"],
        },
      ],
    },
  ],
};

test("slash verb menu still owns /prompts before a space", () => {
  assert.equal(promptsAutocomplete("/prompts", catalogue), null);
  assert.equal(promptsAutocomplete("/pro", catalogue), null);
});

test("after /prompts the popup lists sections", () => {
  const ac = promptsAutocomplete("/prompts ", catalogue);
  assert.ok(ac);
  assert.deepEqual(ac.items.map((i) => i.name), ["help", "deck"]);
  assert.equal(ac.stealEnter, true);
});

test("after a section the popup lists that section's prompts", () => {
  const ac = promptsAutocomplete("/prompts help ", catalogue);
  assert.ok(ac);
  assert.deepEqual(ac.items.map((i) => i.name), ["agents", "sharing"]);
});

test("section prefix filters the section list", () => {
  const ac = promptsAutocomplete("/prompts he", catalogue);
  assert.ok(ac);
  assert.deepEqual(ac.items.map((i) => i.name), ["help"]);
});

test("the prompt list shows the full variable hint", () => {
  const ac = promptsAutocomplete("/prompts deck ", catalogue);
  assert.ok(ac);
  assert.equal(
    ac.items[0]?.description,
    "needs {PROJECT}, {PERIOD_START}, {PERIOD_END}",
  );
});

test("a prompt with variables shows the names it needs", () => {
  const ac = promptsAutocomplete("/prompts deck latest", catalogue);
  assert.ok(ac);
  assert.equal(ac.stealEnter, false);
  assert.equal(
    ac.items[0]?.description,
    "needs {PROJECT}, {PERIOD_START}, {PERIOD_END}",
  );
});

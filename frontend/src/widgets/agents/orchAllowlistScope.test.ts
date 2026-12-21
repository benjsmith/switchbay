import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import {
  DENIED_SCOPE_TOOLTIP,
  deniedModelsScope,
  deniedScopeHint,
} from "./orchAllowlistScope.ts";

const here = dirname(fileURLToPath(import.meta.url));

test("missing or unknown scope defaults to global", () => {
  assert.equal(deniedModelsScope(undefined), "global");
  assert.equal(deniedModelsScope(null), "global");
  assert.equal(deniedModelsScope("global"), "global");
  assert.equal(deniedModelsScope("desk"), "global");
  assert.equal(deniedModelsScope("local"), "local");
});

test("scope hints say whether the list is shared or workspace-only", () => {
  assert.match(deniedScopeHint("global"), /every workspace/);
  assert.match(deniedScopeHint("local"), /this workspace only/);
});

test("hover tooltip explains Global and Local", () => {
  assert.match(DENIED_SCOPE_TOOLTIP, /Global:/);
  assert.match(DENIED_SCOPE_TOOLTIP, /every workspace/);
  assert.match(DENIED_SCOPE_TOOLTIP, /Local:/);
  assert.match(DENIED_SCOPE_TOOLTIP, /this workspace/);
});

test("Settings allowlist box has a Global / Local toggle with the hover tooltip", () => {
  const settings = readFileSync(join(here, "../../layout/SettingsModal.tsx"), "utf8");
  const panel = readFileSync(join(here, "OrchModelAllowlist.tsx"), "utf8");
  assert.match(settings, /AutoModelAllowlistPanel/);
  assert.match(settings, /showScopeToggle/);
  assert.match(panel, /aria-label="Allowlist scope"/);
  assert.match(panel, />\s*Global\s*</);
  assert.match(panel, />\s*Local\s*</);
  assert.match(panel, /title=\{DENIED_SCOPE_TOOLTIP\}/);
  assert.match(panel, /aria-pressed=\{scope === "global"\}/);
  assert.match(panel, /aria-pressed=\{scope === "local"\}/);
});

import assert from "node:assert/strict";
import { test } from "node:test";
import {
  allowlistSaveHint,
  applyOptimisticDeselect,
  applyOptimisticToggle,
  controlsLocked,
  deniedModelsScope,
  deniedScopeHint,
  isCurrentRequest,
  nextAllowlistScope,
  rollbackToggle,
  scopeToggleView,
} from "./orchAllowlistScope.ts";

const rows = [
  { key: "github_copilot/gpt-5.4", provider: "github_copilot", allowed: true },
  { key: "github_copilot/gpt-4o", provider: "github_copilot", allowed: true },
  { key: "mlx/qwen", provider: "mlx", allowed: true },
];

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

test("toggle view reports pressed state and the Global / Local tooltip", () => {
  const globalView = scopeToggleView("global");
  assert.equal(globalView.globalPressed, true);
  assert.equal(globalView.localPressed, false);
  assert.match(globalView.tooltip, /Global:/);
  assert.match(globalView.tooltip, /every workspace/);
  assert.match(globalView.tooltip, /Local:/);
  assert.match(globalView.tooltip, /this workspace/);

  const localView = scopeToggleView("local");
  assert.equal(localView.globalPressed, false);
  assert.equal(localView.localPressed, true);
  assert.equal(localView.tooltip, globalView.tooltip);
});

test("scope clicks switch only when idle and the other side is chosen", () => {
  assert.equal(nextAllowlistScope("global", "local", false), "local");
  assert.equal(nextAllowlistScope("local", "global", false), "global");
  assert.equal(nextAllowlistScope("global", "global", false), null);
  assert.equal(nextAllowlistScope("global", "local", true), null);
});

test("optimistic toggle and rollback restore the previous checkbox", () => {
  const unchecked = applyOptimisticToggle(rows, "github_copilot/gpt-5.4", false);
  assert.equal(unchecked.find((row) => row.key === "github_copilot/gpt-5.4")?.allowed, false);
  assert.equal(unchecked.find((row) => row.key === "mlx/qwen")?.allowed, true);
  const restored = rollbackToggle(unchecked, "github_copilot/gpt-5.4", true);
  assert.equal(restored.find((row) => row.key === "github_copilot/gpt-5.4")?.allowed, true);
});

test("deselect all keeps the last allowed model when nothing else is on", () => {
  const mixed = applyOptimisticDeselect(rows, "github_copilot");
  assert.equal(mixed.filter((row) => row.provider === "github_copilot" && row.allowed).length, 0);
  assert.equal(mixed.find((row) => row.key === "mlx/qwen")?.allowed, true);

  const onlyCopilot = rows.map((row) => (
    row.provider === "mlx" ? { ...row, allowed: false } : row
  ));
  const kept = applyOptimisticDeselect(onlyCopilot, "github_copilot");
  assert.equal(kept.filter((row) => row.allowed).length, 1);
  assert.equal(kept.find((row) => row.key === "github_copilot/gpt-5.4")?.allowed, true);
});

test("failed saves explain the miss, and stale loads are ignored", () => {
  assert.equal(allowlistSaveHint(500), "Could not save the allowlist.");
  assert.equal(allowlistSaveHint(null), "Could not save the allowlist.");
  assert.match(allowlistSaveHint(404), /current daemon/);
  assert.equal(isCurrentRequest(2, 2), true);
  assert.equal(isCurrentRequest(1, 2), false);
  assert.equal(controlsLocked(true), true);
  assert.equal(controlsLocked(false), false);
});

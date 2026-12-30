import assert from "node:assert/strict";
import { test } from "node:test";
import { mergePendingPermissions } from "./pendingPermissions.ts";

type Card = { req_id: string; state: string; label: string };

function gens(arrived: Record<string, number>, resolved: Record<string, number> = {}) {
  return {
    arrivedGen: (id: string) => arrived[id] ?? 0,
    resolvedGen: (id: string) => resolved[id] ?? 0,
  };
}

test("a stale empty snapshot keeps a card that arrived after the fetch started", () => {
  const live: Card = { req_id: "perm-enter-1", state: "pending", label: "live" };
  const g = gens({ "perm-enter-1": 4 });
  const merged = mergePendingPermissions([live], [], 3, g.arrivedGen, g.resolvedGen);
  assert.deepEqual(merged, [live]);
});

test("a stale snapshot does not resurrect a card settled after the fetch started", () => {
  const server: Card = { req_id: "perm-deny-1", state: "pending", label: "server" };
  const g = gens({ "perm-deny-1": 2 }, { "perm-deny-1": 5 });
  const merged = mergePendingPermissions([], [server], 3, g.arrivedGen, g.resolvedGen);
  assert.deepEqual(merged, []);
});

test("the snapshot re-offers a pending card that is not on screen yet", () => {
  const server: Card = { req_id: "perm-reload-1", state: "pending", label: "server" };
  const g = gens({});
  const merged = mergePendingPermissions([], [server], 1, g.arrivedGen, g.resolvedGen);
  assert.deepEqual(merged, [server]);
});

test("a card already on screen keeps its local row", () => {
  const live: Card = { req_id: "perm-deny-1", state: "pending", label: "typed" };
  const server: Card = { req_id: "perm-deny-1", state: "pending", label: "server" };
  const g = gens({ "perm-deny-1": 2 });
  const merged = mergePendingPermissions([live], [server], 3, g.arrivedGen, g.resolvedGen);
  assert.equal(merged.length, 1);
  assert.equal(merged[0], live);
});

test("a pending card missing from a newer snapshot is dropped", () => {
  const live: Card = { req_id: "perm-old-1", state: "pending", label: "stale" };
  const g = gens({ "perm-old-1": 2 });
  const merged = mergePendingPermissions([live], [], 3, g.arrivedGen, g.resolvedGen);
  assert.deepEqual(merged, []);
});

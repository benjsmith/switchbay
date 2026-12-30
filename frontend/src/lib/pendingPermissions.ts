/** Merge a pending-permission snapshot with cards already on screen.
 *
 *  `/api/permission/pending` is a snapshot. A card that arrives over the
 *  socket after the request starts is absent from that snapshot, and a
 *  card settled after the request starts can still be listed. Replacing
 *  the rail from the snapshot alone drops the live card.
 */

export type PendingPermLike = {
  req_id: string;
  state: string;
};

export function mergePendingPermissions<T extends PendingPermLike>(
  local: readonly T[],
  server: readonly T[],
  startedGen: number,
  arrivedGen: (reqId: string) => number,
  resolvedGen: (reqId: string) => number,
): T[] {
  const localById = new Map(local.map((row) => [row.req_id, row]));
  const merged: T[] = [];
  const seen = new Set<string>();
  for (const row of server) {
    if (resolvedGen(row.req_id) > startedGen) continue;
    seen.add(row.req_id);
    merged.push(localById.get(row.req_id) ?? row);
  }
  for (const row of local) {
    if (seen.has(row.req_id)) continue;
    if (row.state !== "pending") continue;
    if (arrivedGen(row.req_id) > startedGen) merged.push(row);
  }
  return merged;
}

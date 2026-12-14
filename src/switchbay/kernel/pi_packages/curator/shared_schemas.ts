/**
 * Tool descriptions and parameter schemas that come from the Python tool
 * registry, not from this pack. See switchbay/pi_schemas.py for why and for
 * how shared_schemas.json is regenerated.
 */
import { readFileSync } from "node:fs";

export type SharedTool = {
  name: string;
  description: string;
  parameters: Record<string, unknown>;
};

const isRecord = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);

/** Reads and checks the file; a malformed file stops the pack at start-up. */
export function loadSharedTools(file: URL | string = new URL("./shared_schemas.json", import.meta.url)): SharedTool[] {
  const parsed: unknown = JSON.parse(readFileSync(file, "utf8"));
  if (!isRecord(parsed)) {
    throw new Error("shared_schemas.json must hold an object of tools");
  }
  return Object.entries(parsed).map(([name, entry]) => {
    if (!isRecord(entry) || typeof entry.description !== "string" || !isRecord(entry.parameters)) {
      throw new Error("shared_schemas.json: " + name + " needs a description and a parameters object");
    }
    return { name, description: entry.description, parameters: entry.parameters };
  });
}

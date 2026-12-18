/** The thread the workbench is showing. Policy requests attach it.

Kept on globalThis so the policy modules can read it without a local
import. Node runs those modules directly in the race tests, and that
loader does not resolve an extensionless TypeScript import.
*/

const KEY = "__switchbayFocusedThread";

export function setFocusedThreadId(next: string | null): void {
  (globalThis as Record<string, unknown>)[KEY] = next || "";
}

export function getFocusedThreadId(): string | null {
  const value = (globalThis as Record<string, unknown>)[KEY];
  return typeof value === "string" && value ? value : null;
}

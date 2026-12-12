/**
 * Keeps what a spawned mock backend prints, so a spec that cannot reach it
 * can say why: its exit status and the end of its stdout and stderr.
 */
import type { ChildProcess } from "node:child_process";

const KEEP = 8_000;

let out = "";
let err = "";
let exit: string | null = null;

function tail(text: string, chunk: Buffer | string): string {
  return (text + chunk.toString()).slice(-KEEP);
}

export function captureMock(proc: ChildProcess): void {
  out = "";
  err = "";
  exit = null;
  proc.stdout?.on("data", (c) => {
    out = tail(out, c);
  });
  proc.stderr?.on("data", (c) => {
    err = tail(err, c);
  });
  proc.on("error", (e) => {
    exit = `could not start: ${e.message}`;
  });
  proc.on("exit", (code, signal) => {
    exit = `exited with ${signal ?? code}`;
  });
}

/** True once the captured process has ended, so a wait can stop early. */
export function mockExited(): boolean {
  return exit !== null;
}

export function mockReport(): string {
  return [
    `mock process: ${exit ?? "still running"}`,
    `stderr:\n${err.trim() || "(empty)"}`,
    `stdout:\n${out.trim() || "(empty)"}`,
  ].join("\n");
}

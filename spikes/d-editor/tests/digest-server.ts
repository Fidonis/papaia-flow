// Starts the digest API (digest/digest_api.py) for the test run.
import { spawn, type ChildProcess } from "node:child_process";
import { resolve } from "node:path";

export const DIGEST_PORT = 56401;
let proc: ChildProcess | undefined;

export async function setup(): Promise<void> {
  proc = spawn("uv", ["run", "--locked", "python", "digest/digest_api.py", String(DIGEST_PORT)], {
    cwd: resolve(import.meta.dirname, ".."),
    stdio: ["ignore", "pipe", "inherit"],
  });
  await new Promise<void>((ok, fail) => {
    proc!.stdout!.on("data", (d: Buffer) => d.toString().includes("digest API") && ok());
    proc!.on("exit", (c) => fail(new Error(`digest API exited ${c}`)));
  });
}

export async function teardown(): Promise<void> {
  proc?.kill();
}

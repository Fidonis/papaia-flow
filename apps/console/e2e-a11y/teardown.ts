// The session of the run is of no use once its server has stopped; it is removed.
import { rmSync } from "node:fs";

export default function teardown(): void {
  const path = process.env.FLOW_A11Y_STORAGE_STATE ?? "";
  if (path !== "") rmSync(path, { force: true });
}

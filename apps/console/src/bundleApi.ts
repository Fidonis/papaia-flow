// Bundles in the library (ADR 0114, #63): a workflow leaves as the signed
// bundle flow-api builds and comes in through POST /imports, which checks
// signature and digests and creates drafts only. The console reads and
// sends the file; it never changes it.

import { postJson, type Fetch } from "./api";

const NAME = /^[a-z][a-z0-9-]{0,62}$/;
/** The largest bundle the console sends; flow-api bounds it again. */
export const BUNDLE_MAX_BYTES = 2 * 1024 * 1024;

export type Imported =
  | { readonly kind: "ok"; readonly workflow: string; readonly version: string; readonly ready: boolean; readonly drafts: readonly string[]; readonly untrusted: boolean }
  | { readonly kind: "refused"; readonly code: string };

/** The signed bundle of a workflow as a file to save; null when flow-api refuses. */
export async function exportBundle(workflow: string, fetcher: Fetch = fetch): Promise<Blob | null> {
  if (!NAME.test(workflow)) {
    return null;
  }
  try {
    const answer = await fetcher(`/api/v1/workflows/${workflow}/bundle`, { credentials: "same-origin" });
    return answer.status === 200 ? await answer.blob() : null;
  } catch {
    return null;
  }
}

/** Hands the file to the browser to save under the workflow's name. */
export function save(workflow: string, file: Blob): void {
  const url = URL.createObjectURL(file);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${workflow}.bundle.json`;
  document.body.append(link);
  link.click();
  link.remove();
  // Some browsers start the download after the click returns.
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

export async function importBundle(text: string, csrf: string, fetcher: Fetch = fetch): Promise<Imported> {
  if (text.length === 0 || new Blob([text]).size > BUNDLE_MAX_BYTES) {
    return { kind: "refused", code: "FLOW-API-INVALID-REQUEST" };
  }
  const answer = await postJson("/api/v1/imports", { bundle: text }, csrf, undefined, fetcher);
  const b = answer.body;
  if (answer.status !== 201) {
    return { kind: "refused", code: typeof b.code === "string" ? b.code : "" };
  }
  const drafts = Array.isArray(b.drafts) ? b.drafts : [];
  return {
    kind: "ok",
    workflow: typeof b.workflow === "string" ? b.workflow : "",
    version: typeof b.version === "string" ? b.version : "",
    ready: b.ready === true,
    untrusted: b.untrusted_origin === true,
    drafts: drafts
      .map((d) => (typeof d === "object" && d !== null ? (d as Record<string, unknown>).workflow : undefined))
      .filter((w): w is string => typeof w === "string" && NAME.test(w)),
  };
}

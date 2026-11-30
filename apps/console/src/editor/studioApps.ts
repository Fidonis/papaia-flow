// The apps the block "Studio-App" of an approval may name (FL-24, FLO-37-A6):
// flow-api reads them from Studio with the person's exchanged token
// (GET /auth/studio-apps), so only apps she may use are offered. Standalone,
// or without Studio in the platform, the block is locked with its reason.
// The choice only helps: the server keeps the id and refuses the block
// standalone again.

import type { Language } from "@papaia/kit";
import { getJson, type Answer, type Fetch } from "../api";
import { text } from "../i18n";

export interface StudioApp {
  readonly app_ref: string;
  readonly name: string;
  readonly description: string;
}

export type StudioApps =
  | { readonly state: "ready"; readonly apps: readonly StudioApp[] }
  | { readonly state: "locked" | "unavailable"; readonly reason: string };

export const STUDIO_APPS_PATH = "/auth/studio-apps";

const MAX_APPS = 200;
// Studio's bounds (CatalogAppOut, AppCreate): a name of at most 120, a
// description of at most 2000 characters; the server allows a little more of a name.
const MAX_NAME = 200;
const MAX_DESCRIPTION = 2000;
const APP_REF = /^[A-Za-z0-9._:-]{1,128}$/;
// Line breaks and tabs are part of Studio's free text and become single
// spaces; any other control character is outside the contract.
const SPACE = /[\t\n\r ]+/g;
const CONTROL = /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/;

function line(value: unknown, max: number, required: boolean): string | null {
  if (typeof value !== "string" || value.length > max || CONTROL.test(value)) {
    return null;
  }
  const trimmed = value.replace(SPACE, " ").trim();
  return required && trimmed === "" ? null : trimmed;
}

function app(raw: unknown): StudioApp | null {
  if (raw === null || typeof raw !== "object" || Array.isArray(raw)) {
    return null;
  }
  const item = raw as Record<string, unknown>;
  const name = line(item.name, MAX_NAME, true);
  const description = line(item.description ?? "", MAX_DESCRIPTION, false);
  if (typeof item.app_ref !== "string" || !APP_REF.test(item.app_ref) || name === null || description === null) {
    return null;
  }
  return { app_ref: item.app_ref, name, description };
}

/** The answer of the console's route; anything outside it counts as Studio not reachable. */
export function readStudioApps(answer: Answer, lang: Language): StudioApps {
  const outage: StudioApps = { state: "unavailable", reason: text(lang, "editor.studioApp.unavailable") };
  if (answer.status !== 200) {
    return outage;
  }
  const { state, apps, reason } = answer.body;
  if (state === "locked" || state === "unavailable") {
    const said = line(reason, 300, true);
    return said === null ? outage : { state, reason: said };
  }
  if (state !== "ready" || !Array.isArray(apps) || apps.length > MAX_APPS) {
    return outage;
  }
  const read = apps.map(app);
  return read.every((a) => a !== null) ? { state: "ready", apps: read as StudioApp[] } : outage;
}

export async function loadStudioApps(fetcher: Fetch = fetch, lang: Language = "de"): Promise<StudioApps> {
  return readStudioApps(await getJson(STUDIO_APPS_PATH, fetcher, lang), lang);
}

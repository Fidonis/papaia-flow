// Calls of the guided start, the template gallery and the administration
// pages (FL-02, FL-10). Every answer is read field by field; what the console
// shows is text, never markup. Rights are flow-api's: a 403 is shown as such.
import { readCatalogue, type CatalogEntry } from "./editor/catalog";
import type { Language } from "@papaia/kit";
import { getJson, postJson, type Answer, type Fetch } from "./api";

export type Loaded<T> = { readonly kind: "ok"; readonly value: T } | { readonly kind: "forbidden" } | { readonly kind: "failed" };

export interface Template {
  readonly id: string;
  readonly title: string;
  readonly description: string;
  readonly locked: string | null;
}

export interface Created {
  readonly ok: boolean;
  readonly workflow: string;
  readonly problem: string;
}

export interface ServiceAccount {
  readonly account: string;
  readonly purpose: string;
  readonly responsible: readonly string[];
  readonly targets: readonly string[];
  readonly workflows: readonly string[];
}

export interface Service {
  readonly id: string;
  readonly text: string;
}

/** The settings of a release in force (FLO-58-A2): flow-control follows the
 * platform and the operation; anything but "off" is shown as on. */
export interface Approvals {
  readonly fourEyes: boolean;
  readonly releaseAtInstall: boolean;
}

export interface Settings {
  readonly suite: boolean;
  readonly services: readonly Service[];
  readonly approvals: Approvals;
}

const MAX = 500;
const ID = /^[a-z][a-z0-9-]{0,62}$/;

function str(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 && value.length <= MAX ? value : null;
}

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

function inLang(value: unknown, lang: Language): string | null {
  const texts = record(value);
  return texts === null ? null : str(texts[lang]) ?? str(texts.de);
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.flatMap((v) => (str(v) === null ? [] : [v as string])) : [];
}

function loaded<T>(answer: Answer, read: (body: Record<string, unknown>) => T): Loaded<T> {
  if (answer.status === 200) {
    return { kind: "ok", value: read(answer.body) };
  }
  return answer.status === 403 ? { kind: "forbidden" } : { kind: "failed" };
}

/** The answer of `GET /api/v1/start/templates`; malformed entries are left out. */
export function readTemplates(body: Record<string, unknown>, lang: Language): Template[] {
  const list = Array.isArray(body.templates) ? body.templates : [];
  return list.flatMap((raw) => {
    const t = record(raw);
    const id = t === null ? null : str(t.template);
    const title = t === null ? null : inLang(t.title, lang);
    if (t === null || id === null || !ID.test(id) || title === null) {
      return [];
    }
    const locked = record(t.locked);
    return [
      {
        id,
        title,
        description: inLang(t.description, lang) ?? "",
        locked: locked === null ? null : inLang(locked.reason, lang) ?? "",
      },
    ];
  });
}

export async function templates(lang: Language, fetcher?: Fetch): Promise<Loaded<Template[]>> {
  return loaded(await getJson("/api/v1/start/templates", fetcher, lang), (b) => readTemplates(b, lang));
}

/**
 * Event triggers of the add-on links in the person's catalogue, offered as
 * "when something new arrives in an integration" (modul-flow 1.2); flow-api
 * checks the choice against the same catalogue again.
 */
export async function eventTriggers(lang: Language, fetcher?: Fetch): Promise<CatalogEntry[]> {
  const answer = await getJson("/api/v1/catalogue", fetcher, lang);
  if (answer.status !== 200) {
    return [];
  }
  try {
    return readCatalogue(answer.body).filter((e) => e.kind === "trigger" && e.origin === "link" && e.locked === null);
  } catch {
    return [];
  }
}

/** Service accounts the caller may name (`GET /api/v1/service-accounts`). */
export async function usableAccounts(fetcher?: Fetch): Promise<string[]> {
  const answer = await getJson("/api/v1/service-accounts", fetcher);
  return answer.status === 200 ? strings(answer.body.service_accounts) : [];
}

/** `POST /api/v1/start/drafts`; the problem is flow-api's own sentence. */
export async function createDraft(
  request: Record<string, unknown>,
  csrf: string,
  key: string,
  lang: Language,
  fetcher?: Fetch,
): Promise<Created> {
  const answer = await postJson("/api/v1/start/drafts", request, csrf, key, fetcher, lang);
  if (answer.status === 201) {
    return { ok: true, workflow: str(answer.body.workflow) ?? "", problem: "" };
  }
  const issues = Array.isArray(answer.body.issues) ? answer.body.issues : [];
  const first = record(issues[0]);
  const problem = (first === null ? null : str(first.message)) ?? str(answer.body.title) ?? "";
  return { ok: false, workflow: "", problem };
}

export function readServiceAccounts(body: Record<string, unknown>): ServiceAccount[] {
  const list = Array.isArray(body.service_accounts) ? body.service_accounts : [];
  return list.flatMap((raw) => {
    const a = record(raw);
    const account = a === null ? null : str(a.account);
    if (a === null || account === null) {
      return [];
    }
    const workflows = Array.isArray(a.workflows) ? a.workflows : [];
    return [
      {
        account,
        purpose: str(a.purpose) ?? "",
        responsible: strings(a.responsible),
        targets: strings(a.targets),
        workflows: workflows.flatMap((w) => {
          const name = str(record(w)?.workflow);
          return name === null ? [] : [name];
        }),
      },
    ];
  });
}

export async function serviceAccounts(fetcher?: Fetch): Promise<Loaded<ServiceAccount[]>> {
  return loaded(await getJson("/api/v1/admin/service-accounts", fetcher), readServiceAccounts);
}

export function readSettings(body: Record<string, unknown>, lang: Language): Settings {
  const report = record(body.connected_services);
  const list = report !== null && Array.isArray(report.services) ? report.services : [];
  const approvals = record(body.approvals);
  return {
    suite: report?.mode === "suite",
    // Four eyes fail closed: on unless the answer says off; the release at
    // install is off unless the answer says on (its default).
    approvals: { fourEyes: approvals?.four_eyes !== "off", releaseAtInstall: approvals?.release_at_install === "on" },
    services: list.flatMap((raw) => {
      const s = record(raw);
      const id = s === null ? null : str(s.id);
      const line = s === null ? null : inLang(s.text, lang);
      return id === null || line === null ? [] : [{ id, text: line }];
    }),
  };
}

export async function settings(lang: Language, fetcher?: Fetch): Promise<Loaded<Settings>> {
  return loaded(await getJson("/api/v1/admin/settings", fetcher, lang), (b) => readSettings(b, lang));
}

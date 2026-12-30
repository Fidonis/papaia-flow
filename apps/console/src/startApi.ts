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
  /** The number of an own template of the installation (ADR 0189); null for a shipped one. */
  readonly own: number | null;
  /** Whether the person may remove the own template. */
  readonly removable: boolean;
  /** The connections the author chooses when taking it: placeholder, provider and label. */
  readonly connections: readonly NeededConnection[];
  /** The people the author names when taking it: placeholder group and question. */
  readonly who: readonly NeededPeople[];
}

export interface NeededPeople {
  readonly name: string;
  readonly title: string;
}

export interface NeededConnection {
  readonly name: string;
  readonly provider: string;
  readonly title: string;
}

export interface Created {
  readonly ok: boolean;
  readonly workflow: string;
  readonly problem: string;
  /** The code of a refusal, "" without one. */
  readonly code?: string;
}

export interface ServiceAccount {
  readonly account: string;
  readonly purpose: string;
  readonly responsible: readonly string[];
  readonly targets: readonly string[];
  readonly workflows: readonly string[];
}

export type ServiceState = "connected" | "not_connected" | "not_configured" | "absent" | "disturbed";

export interface Service {
  readonly id: string;
  readonly text: string;
  /** Name, state and what the state means, when the report gives them: the page shows the state as a badge. */
  readonly name: string | null;
  readonly state: ServiceState | null;
  readonly note: string;
}

const SERVICE_STATES: ReadonlySet<string> = new Set(["connected", "not_connected", "not_configured", "absent", "disturbed"]);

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

function readNeeded(value: unknown, lang: Language): NeededConnection[] {
  return (Array.isArray(value) ? value : []).flatMap((raw): NeededConnection[] => {
    const c = record(raw);
    const name = str(c?.name);
    const provider = str(c?.provider);
    const title = c === null ? null : inLang(c.title, lang);
    return name === null || !ID.test(name) || provider === null || title === null ? [] : [{ name, provider, title }];
  });
}

function readPeople(value: unknown, lang: Language): NeededPeople[] {
  return (Array.isArray(value) ? value : []).flatMap((raw): NeededPeople[] => {
    const w = record(raw);
    const name = str(w?.name);
    const title = w === null ? null : inLang(w.title, lang);
    return name === null || !ID.test(name) || title === null ? [] : [{ name, title }];
  });
}

/** The answer of `GET /api/v1/start/templates`; malformed entries are left out. */
export function readTemplates(body: Record<string, unknown>, lang: Language): Template[] {
  const list = Array.isArray(body.templates) ? body.templates : [];
  const shipped = list.flatMap((raw): Template[] => {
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
        own: null,
        removable: false,
        connections: readNeeded(t.connections, lang),
        who: readPeople(t.who, lang),
      },
    ];
  });
  return [...shipped, ...readOwn(body, lang)];
}

/** The own templates of the installation in the same answer (ADR 0189). */
function readOwn(body: Record<string, unknown>, lang: Language): Template[] {
  const list = Array.isArray(body.own) ? body.own : [];
  return list.flatMap((raw): Template[] => {
    const t = record(raw);
    const own = t !== null && typeof t.own_template === "number" && Number.isInteger(t.own_template) && t.own_template > 0 ? t.own_template : null;
    const title = t === null ? null : inLang(t.title, lang);
    if (t === null || own === null || title === null) {
      return [];
    }
    const locked = record(t.locked);
    return [
      {
        id: `own-${own}`,
        title,
        description: inLang(t.description, lang) ?? "",
        locked: locked === null ? null : inLang(locked.reason, lang) ?? "",
        own,
        removable: t.removable === true,
        connections: [],
        who: [],
      },
    ];
  });
}

/** `POST /api/v1/workflows/{name}/template`: the active version as an own template (ADR 0189). */
export async function saveTemplate(
  workflow: string,
  request: { readonly title: string; readonly description: string },
  csrf: string,
  lang: Language,
  fetcher?: Fetch,
): Promise<{ readonly ok: boolean; readonly code: string; readonly problem: string }> {
  if (!ID.test(workflow)) {
    return { ok: false, code: "", problem: "" };
  }
  const body = request.description === "" ? { title: request.title } : request;
  const answer = await postJson(`/api/v1/workflows/${workflow}/template`, body, csrf, crypto.randomUUID(), fetcher, lang);
  if (answer.status === 201) {
    return { ok: true, code: "", problem: "" };
  }
  return { ok: false, code: str(answer.body.code) ?? "", problem: str(answer.body.title) ?? "" };
}

/** `DELETE /api/v1/start/templates/{n}`; drafts made from it stay. */
export async function removeTemplate(own: number, csrf: string, fetcher: Fetch = fetch): Promise<boolean> {
  try {
    const answer = await fetcher(`/api/v1/start/templates/${own}`, {
      method: "DELETE",
      credentials: "same-origin",
      headers: { Accept: "application/json", "X-Flow-CSRF": csrf, "Idempotency-Key": crypto.randomUUID() },
    });
    return answer.status === 200;
  } catch {
    return false;
  }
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
  return { ok: false, workflow: "", problem, code: str(answer.body.code) ?? "" };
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
        // The display names flow-api reads from the directory, the ids without them.
        responsible: Array.isArray(a.responsible_names) && a.responsible_names.length === strings(a.responsible).length ? strings(a.responsible_names) : strings(a.responsible),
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
      if (id === null || line === null) {
        return [];
      }
      const state = str(s?.state);
      const reason = record(s?.reason);
      return [
        {
          id,
          text: line,
          name: inLang(s?.name, lang),
          state: state !== null && SERVICE_STATES.has(state) ? (state as ServiceState) : null,
          note: (reason === null ? inLang(s?.note, lang) : inLang(reason, lang)) ?? "",
        },
      ];
    }),
  };
}

export async function settings(lang: Language, fetcher?: Fetch): Promise<Loaded<Settings>> {
  return loaded(await getJson("/api/v1/admin/settings", fetcher, lang), (b) => readSettings(b, lang));
}

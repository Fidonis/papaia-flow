// Calls of the administration pages "Verbindungen", "Angebundene Dienste",
// "Not-Aus" and "Prüfspur" (FL-10, FL-34, FL-37, FL-40). Every answer is read
// field by field; what the console shows is text, never markup. Rights are
// flow-api's: a 403 is shown as "Kein Zugang". A secret goes to flow-api in
// one request and is never asked for again: no call here reads a value.
import type { Language } from "@papaia/kit";
import { getJson, postJson, type Answer, type Fetch } from "./api";
import { day } from "./runs";
import type { Loaded } from "./startApi";

const MAX = 500;
export const NAME = /^[a-z][a-z0-9-]{0,62}$/;
export const EFFECTS = ["read", "write", "send"] as const;
export const DATA_CLASSES = [
  "public",
  "internal",
  "partner_contact",
  "personal",
  "employee",
  "confidential",
  "special",
  "professional_secret",
] as const;

export interface UseRight {
  readonly id: number;
  readonly kind: string;
  readonly subject: string;
  /** Display name of a person from the directory; "" for a group or without one. */
  readonly name: string;
}

export interface Connection {
  readonly name: string;
  readonly folder: string;
  readonly provider: string;
  readonly effect: string;
  readonly hosts: readonly string[];
  readonly dataClass: string;
  readonly inForce: number | null;
  readonly state: string;
  readonly useRights: readonly UseRight[];
}

export interface ServiceLine {
  readonly id: string;
  readonly name: string;
  readonly state: "connected" | "not_connected" | "not_configured" | "absent" | "disturbed";
  readonly reason: string;
}

export interface Services {
  readonly suite: boolean;
  readonly services: readonly ServiceLine[];
}

export interface Halt {
  readonly stopped: boolean;
  readonly notice: string;
  /** Scopes whose switch is on: `global`, `platform`, `folder:a/b`, `workflow:name`, ... */
  readonly switches: readonly string[];
  /** Since when, by whom and why each switch is on (ADR 0225). */
  readonly details: readonly SwitchDetail[];
}

export interface SwitchDetail {
  readonly scope: string;
  /** ISO time; "" when the audit names none. */
  readonly at: string;
  /** The display name of who set it; "" when unknown. */
  readonly by: string;
  readonly reason: string;
}

export interface AuditRow {
  /** ISO time of the row; "" when flow-api named none. */
  readonly at: string;
  readonly action: string;
  readonly actor: string;
  /** Display name from the directory; "" for a service or an unknown subject. */
  readonly actorName: string;
  readonly reason: string;
  readonly run: string;
  readonly scope: string;
  /** The object of a decision, `approval_task/<id>`. */
  readonly object: string;
  /** `done`, `denied` or `error`. */
  readonly result: string;
  /** The code of a refused or failed action. */
  readonly code: string;
  /** The deployment digest a started run runs. */
  readonly version: string;
  /** The number of that version ("1.2"); "" where flow-api names none. */
  readonly versionNumber: string;
}

/** How long the approval evidence is kept and its persons named, in years (GW-33, P-21). */
export interface EvidenceRetention {
  readonly years: number;
  readonly plainYears: number;
}

export type Audit =
  | { readonly kind: "rows"; readonly rows: readonly AuditRow[]; readonly retention?: EvidenceRetention | null }
  | { readonly kind: "platform" };

/** The retention flow-api names beside the rows; null when it names none. */
export function readRetention(body: Record<string, unknown>): EvidenceRetention | null {
  const r = record(body.retention);
  const years = r?.evidence_years;
  const plain = r?.evidence_plain_years;
  const whole = (v: unknown): v is number => typeof v === "number" && Number.isInteger(v) && v >= 0 && v <= 100;
  return whole(years) && whole(plain) && years >= 1 ? { years, plainYears: plain } : null;
}

/** What a writing call ended with: done, refused for rights, or flow-api's sentence. */
export type Outcome = { readonly ok: true } | { readonly ok: false; readonly forbidden: boolean; readonly problem: string };

function str(value: unknown, max = MAX): string | null {
  return typeof value === "string" && value.length > 0 && value.length <= max ? value : null;
}

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.flatMap((v) => (str(v) === null ? [] : [v as string])) : [];
}

function inLang(value: unknown, lang: Language): string | null {
  const texts = record(value);
  return texts === null ? null : str(texts[lang]) ?? str(texts.de);
}

function loaded<T>(answer: Answer, read: (body: Record<string, unknown>) => T): Loaded<T> {
  if (answer.status === 200) {
    return { kind: "ok", value: read(answer.body) };
  }
  return answer.status === 403 ? { kind: "forbidden" } : { kind: "failed" };
}

function outcome(answer: Answer): Outcome {
  if (answer.status >= 200 && answer.status < 300) {
    return { ok: true };
  }
  const issues = Array.isArray(answer.body.issues) ? answer.body.issues : [];
  const first = record(issues[0]);
  const problem = (first === null ? null : str(first.message)) ?? str(answer.body.detail) ?? str(answer.body.title) ?? "";
  return { ok: false, forbidden: answer.status === 403, problem };
}

export function readConnections(body: Record<string, unknown>): Connection[] {
  const list = Array.isArray(body.connections) ? body.connections : [];
  return list.flatMap((raw) => {
    const c = record(raw);
    const name = c === null ? null : str(c.name);
    if (c === null || name === null || !NAME.test(name)) {
      return [];
    }
    const rights = Array.isArray(c.use_rights) ? c.use_rights : [];
    return [
      {
        name,
        folder: str(c.folder) ?? "/",
        provider: str(c.provider) ?? "",
        effect: str(c.effect) ?? "",
        hosts: strings(c.hosts),
        dataClass: str(c.data_class) ?? "",
        inForce: typeof c.in_force === "number" ? c.in_force : null,
        state: str(c.state) ?? "",
        useRights: rights.flatMap((r) => {
          const right = record(r);
          const subject = right === null ? null : str(right.subject);
          const kind = right === null ? null : str(right.kind);
          return right === null || subject === null || kind === null || typeof right.id !== "number"
            ? []
            : [{ id: right.id, kind, subject, name: str(right.name) ?? "" }];
        }),
      },
    ];
  });
}

export async function connections(fetcher?: Fetch): Promise<Loaded<Connection[]>> {
  return loaded(await getJson("/api/v1/admin/connections", fetcher), readConnections);
}

export interface NewConnection {
  readonly name: string;
  readonly contract: string;
  readonly provider: string;
  readonly effect: string;
  readonly hosts: readonly string[];
  readonly data_class: string;
  readonly folder: string;
}

export async function createConnection(spec: NewConnection, csrf: string, key: string, lang: Language, fetcher?: Fetch): Promise<Outcome> {
  return outcome(await postJson("/api/v1/connections", spec, csrf, key, fetcher, lang));
}

export async function share(
  connection: string,
  kind: string,
  subject: string,
  csrf: string,
  key: string,
  lang: Language,
  fetcher?: Fetch,
): Promise<Outcome> {
  const path = `/api/v1/connections/${encodeURIComponent(connection)}/use-rights`;
  return outcome(await postJson(path, { kind, subject }, csrf, key, fetcher, lang));
}

/** Sets a secret; the value is sent once and the answer never carries it. */
export async function setSecret(
  connection: string,
  name: string,
  value: string,
  csrf: string,
  key: string,
  lang: Language,
  fetcher?: Fetch,
): Promise<Outcome> {
  const path = `/api/v1/connections/${encodeURIComponent(connection)}/secrets`;
  return outcome(await postJson(path, { name, value }, csrf, key, fetcher, lang));
}

const STATES = new Set(["connected", "not_connected", "not_configured", "absent", "disturbed"]);

export function readServices(body: Record<string, unknown>, lang: Language): Services {
  const report = record(body.connected_services);
  const list = report !== null && Array.isArray(report.services) ? report.services : [];
  return {
    suite: report?.mode === "suite",
    services: list.flatMap((raw) => {
      const s = record(raw);
      const id = s === null ? null : str(s.id);
      const name = s === null ? null : inLang(s.name, lang);
      const state = s === null ? null : str(s.state);
      if (id === null || name === null || state === null || !STATES.has(state)) {
        return [];
      }
      return [{ id, name, state: state as ServiceLine["state"], reason: inLang(s?.reason, lang) ?? "" }];
    }),
  };
}

/** The connected services: the report of the diagnosis command (`GET /api/v1/admin/settings`). */
export async function services(lang: Language, fetcher?: Fetch): Promise<Loaded<Services>> {
  return loaded(await getJson("/api/v1/admin/settings", fetcher, lang), (b) => readServices(b, lang));
}

export function readHalt(body: Record<string, unknown>, lang: Language): Halt {
  const list = Array.isArray(body.switches) ? body.switches : [];
  return {
    stopped: body.stopped === true,
    notice: inLang(body.notice, lang) ?? str(body.notice) ?? "",
    switches: strings(list).filter((s) => s.length <= 300),
    details: (Array.isArray(body.details) ? body.details : []).flatMap((raw): SwitchDetail[] => {
      const d = record(raw);
      const scope = d === null ? null : str(d.scope);
      return d === null || scope === null ? [] : [{ scope, at: str(d.at) ?? "", by: (str(d.by) ?? "").slice(0, 200), reason: (str(d.reason) ?? "").slice(0, 500) }];
    }),
  };
}

export async function halt(lang: Language, fetcher?: Fetch): Promise<Loaded<Halt>> {
  return loaded(await getJson("/api/v1/admin/emergency-stop", fetcher, lang), (b) => readHalt(b, lang));
}

/** `POST /api/v1/switches`: a scope `global`, `folder:/a` or `workflow:name` on or off. */
export async function setSwitch(scope: string, on: boolean, reason: string, csrf: string, key: string, lang: Language, fetcher?: Fetch): Promise<Outcome> {
  return outcome(await postJson("/api/v1/switches", { scope, on, reason }, csrf, key, fetcher, lang));
}

export interface AuditFilter {
  readonly action: string;
  readonly actor: string;
  readonly run: string;
  /** The first and the last day of the period ("2026-10-01"), whole days in the browser's time zone. */
  readonly from: string;
  readonly to: string;
}

/** The query of an audit filter: the days as the instants flow-api takes (#66). */
export function auditQuery(filter: AuditFilter): URLSearchParams {
  const query = new URLSearchParams();
  for (const key of ["action", "actor", "run"] as const) {
    if (filter[key].trim() !== "") {
      query.set(key, filter[key].trim());
    }
  }
  const since = filter.from === "" ? null : day(filter.from, false);
  const until = filter.to === "" ? null : day(filter.to, true);
  if (since !== null) {
    query.set("since", since.toISOString());
  }
  if (until !== null) {
    query.set("until", until.toISOString());
  }
  return query;
}

export function readAudit(body: Record<string, unknown>): AuditRow[] {
  const list = Array.isArray(body.audit) ? body.audit : [];
  return list.flatMap((raw) => {
    const r = record(raw);
    const action = r === null ? null : str(r.action);
    if (r === null || action === null) {
      return [];
    }
    return [
      {
        at: str(r.at) ?? "",
        action,
        actor: str(r.actor) ?? "",
        actorName: str(r.actor_name) ?? "",
        reason: str(r.reason) ?? "",
        run: typeof r.run === "number" ? String(r.run) : "",
        scope: str(r.scope) ?? "",
        object: str(r.object) ?? "",
        result: str(r.result) ?? "",
        code: str(r.code) ?? "",
        version: str(r.version) ?? "",
        versionNumber: str(r.version_number) ?? "",
      },
    ];
  });
}

/** The audit trail of the standalone edition; in the stack flow-api says 404 and it is the Manager's. */
export async function audit(filter: AuditFilter, fetcher?: Fetch): Promise<Loaded<Audit>> {
  const shown = auditQuery(filter).toString();
  const answer = await getJson(`/api/v1/audit${shown === "" ? "" : `?${shown}`}`, fetcher);
  if (answer.status === 404) {
    return { kind: "ok", value: { kind: "platform" } };
  }
  return loaded(answer, (b) => ({ kind: "rows", rows: readAudit(b), retention: readRetention(b) }));
}

/** A connection the editor may offer, with the provider it belongs to ("" when not named). */
export interface UsableConnection {
  readonly name: string;
  readonly provider: string;
}

/** Connections the editor offers for a step of a workflow in `folder`. */
export async function usableConnections(folder: string, fetcher?: Fetch): Promise<UsableConnection[]> {
  const answer = await getJson(`/api/v1/editor/connections?folder=${encodeURIComponent(folder)}`, fetcher);
  if (answer.status !== 200 || !Array.isArray(answer.body.connections)) {
    return [];
  }
  return answer.body.connections.flatMap((raw) => {
    const name = str(record(raw)?.name);
    const provider = str(record(raw)?.provider) ?? "";
    return name === null || !NAME.test(name) ? [] : [{ name, provider }];
  });
}

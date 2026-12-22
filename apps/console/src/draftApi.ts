// The editor's draft over flow-api (FL-04 no. 9 and 14, FLO-04-A4, A8; ADR
// 0166). Every address is built from a workflow name that passed NAME, never
// from free text; flow-api checks the rights, the lock and the revision of
// every save again. A writing call carries the session's synchronizer token
// and a fresh idempotency key, like every other writing call of the console.

import { readLibrary } from "./libraryApi";
import { getJson, type Answer, type Fetch } from "./api";
import { type UsableConnection, usableConnections } from "./adminApi";
import { readCatalogue, type CatalogEntry } from "./editor/catalog";
import { ASSIGNEE_CODES, type AssigneeCode, type Problem } from "./editor/form";
import type { Definition } from "./editor/structure";
import { usableAccounts } from "./startApi";

export const NAME = /^[a-z][a-z0-9-]{0,62}$/;
export const FOLDER = /^[a-z][a-z0-9-]{0,62}(\/[a-z][a-z0-9-]{0,62}){0,3}$/;
const API = "/api/v1";
const REVISION = /^[0-9]{1,18}$/;

export interface Lock {
  readonly holder: string;
  readonly mine: boolean;
}

export interface Draft {
  readonly workflow: string;
  readonly revision: string;
  readonly document: Definition;
  readonly lock: Lock | null;
}

/** What a save came to; `problem` is flow-api's own sentence of a refusal. */
export type Saved =
  | { readonly kind: "saved"; readonly revision: string; readonly at: string }
  | { readonly kind: "conflict"; readonly by: string; readonly revision: string }
  | { readonly kind: "locked"; readonly holder: string }
  | {
      readonly kind: "refused";
      readonly status: number;
      readonly problem: string;
      readonly issues: number;
      /** The codes of flow-api's findings, so the editor can name the real reason. */
      readonly codes?: readonly string[];
      /** The place of the first finding in the definition (a JSON Pointer), "" without one. */
      readonly firstPath?: string;
    };

export interface DraftApi {
  readonly catalogue: (lang: string) => Promise<CatalogEntry[] | null>;
  readonly read: (workflow: string) => Promise<Draft | "missing" | null>;
  /** `revision` is the one the draft was read with; "" for a workflow that has none yet. */
  readonly save: (workflow: string, definition: Definition, revision: string, csrf: string, lang: string) => Promise<Saved>;
  readonly lock: (workflow: string, csrf: string) => Promise<Lock | null>;
  readonly release: (workflow: string, csrf: string) => void;
  /** Service accounts the person may name as the identity (`GET /api/v1/service-accounts`). */
  readonly accounts?: () => Promise<readonly string[]>;
  /** Connections in force the person may choose for a step of a workflow in `folder` ("/a/b"). */
  readonly connections?: (folder: string) => Promise<UsableConnection[]>;
  /** flow-api's findings about who decides the approvals of the draft (FLO-30), at their fields. */
  readonly assignees?: (definition: Definition, csrf: string, lang: string) => Promise<Problem[]>;
  /** Workflows of the library the person sees, offered to a subflow step (ADR 0064). */
  readonly workflows?: () => Promise<readonly { readonly workflow: string; readonly title: string; readonly status: string }[]>;
}

// The kind of an assignee in the words of the finding's sentence.
const KINDS: Readonly<Record<string, Readonly<Record<string, string>>>> = {
  de: { person: "Person", group: "Gruppe", role: "Rolle" },
  en: { person: "person", group: "group", role: "role" },
};

function isAssigneeCode(code: unknown): code is AssigneeCode {
  return ASSIGNEE_CODES.some((c) => c === code);
}

/** The findings of `POST /workflows/assignees` the editor understands; others are left out. */
export function assigneeProblems(body: Readonly<Record<string, unknown>>, lang: string): Problem[] {
  const words = KINDS[lang] ?? KINDS.en ?? {};
  const out: Problem[] = [];
  for (const issue of Array.isArray(body.issues) ? body.issues : []) {
    if (!isRecord(issue) || !isAssigneeCode(issue.code) || typeof issue.step !== "string" || typeof issue.field !== "string") {
      continue;
    }
    const values = isRecord(issue.values) ? issue.values : {};
    const kind = text(values.kind, 16);
    out.push({
      code: issue.code,
      step: issue.step,
      field: issue.field,
      values: { step: text(values.step), kind: words[kind] ?? kind, name: text(values.name, 4000) },
      // flow-api only notes what it could not check; such a note blocks nothing.
      ...(issue.severity === "warning" ? { warning: true as const } : {}),
    });
  }
  return out;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function text(value: unknown, max = 255): string {
  return typeof value === "string" && value.length <= max ? value : "";
}

function lockOf(value: unknown): Lock | null {
  return isRecord(value) && typeof value.mine === "boolean" ? { holder: text(value.holder), mine: value.mine } : null;
}

function path(workflow: string, rest: string): string {
  if (!NAME.test(workflow)) {
    throw new Error("not a workflow name");
  }
  return `${API}/workflows/${workflow}${rest}`;
}

function key(): string {
  return globalThis.crypto.randomUUID();
}

async function send(fetcher: Fetch, address: string, init: RequestInit, csrf: string, lang?: string): Promise<Answer> {
  let response: Response;
  try {
    response = await fetcher(address, {
      ...init,
      credentials: "same-origin",
      headers: {
        Accept: "application/json",
        ...(lang === undefined ? {} : { "Accept-Language": lang }),
        "Content-Type": "application/json",
        "X-Flow-CSRF": csrf,
        "Idempotency-Key": key(),
        ...(init.headers as Record<string, string> | undefined),
      },
    });
  } catch {
    return { status: 0, body: {} };
  }
  let body: unknown = {};
  try {
    body = await response.json();
  } catch {
    body = {};
  }
  return { status: response.status, body: isRecord(body) ? body : {} };
}

/** flow-api's answer to a save, read into what the editor shows. */
export function savedOf(answer: Answer): Saved {
  const { status, body } = answer;
  if (status === 200 && REVISION.test(text(body.revision))) {
    return { kind: "saved", revision: text(body.revision), at: text(body.saved_at) };
  }
  if (status === 412 && body.code === "FLOW-DRAFT-CONFLICT") {
    return { kind: "conflict", by: text(body.by), revision: text(body.revision) };
  }
  if (status === 409 && body.code === "FLOW-DRAFT-LOCKED") {
    return { kind: "locked", holder: text(body.holder) };
  }
  return {
    kind: "refused",
    status,
    problem: text(body.title, 500),
    issues: Array.isArray(body.issues) ? body.issues.length : 0,
    codes: Array.isArray(body.issues)
      ? [...new Set(body.issues.map((i: unknown) => (isRecord(i) ? text(i.code, 80) : "")).filter((c: string) => /^FLOW-[A-Z0-9-]+$/.test(c)))].slice(0, 50)
      : [],
    ...(Array.isArray(body.issues) && isRecord(body.issues[0]) && text(body.issues[0].path, 500) !== "" ? { firstPath: text(body.issues[0].path, 500) } : {}),
  };
}

export function draftApi(fetcher: Fetch = (input, init) => fetch(input, init)): DraftApi {
  return {
    accounts: () => usableAccounts(fetcher),
    workflows: async () =>
      ((await readLibrary({ q: "", status: "", trigger: "", folder: "" }, fetcher))?.workflows ?? []).map((w) => ({ workflow: w.workflow, title: w.title, status: w.status })),
    connections: (folder) => usableConnections(folder, fetcher),
    assignees: async (definition, csrf, lang) => {
      const answer = await send(
        fetcher,
        `${API}/workflows/assignees`,
        { method: "POST", body: JSON.stringify({ definition: JSON.stringify(definition) }) },
        csrf,
        lang,
      );
      return answer.status === 200 ? assigneeProblems(answer.body, lang) : [];
    },
    catalogue: async (lang) => {
      const answer = await getJson(`${API}/catalogue`, fetcher, lang);
      if (answer.status !== 200) {
        return null;
      }
      try {
        return readCatalogue(answer.body);
      } catch {
        return null;
      }
    },
    read: async (workflow) => {
      const answer = await getJson(path(workflow, "/draft"), fetcher);
      if (answer.status === 404) {
        return "missing";
      }
      const { body } = answer;
      if (answer.status !== 200 || !isRecord(body.document) || !REVISION.test(text(body.revision))) {
        return null;
      }
      return { workflow, revision: text(body.revision), document: body.document, lock: lockOf(body.lock) };
    },
    save: async (workflow, definition, revision, csrf, lang) => {
      const tag: Record<string, string> = revision === "" ? { "If-None-Match": "*" } : { "If-Match": `"${revision}"` };
      const answer = await send(
        fetcher,
        path(workflow, "/draft"),
        { method: "PUT", headers: tag, body: JSON.stringify({ definition: JSON.stringify(definition) }) },
        csrf,
        lang,
      );
      return savedOf(answer);
    },
    lock: async (workflow, csrf) => {
      const answer = await send(fetcher, path(workflow, "/edit-lock"), { method: "POST", body: "{}" }, csrf);
      if (answer.status === 409 && answer.body.code === "FLOW-DRAFT-LOCKED") {
        return { holder: text(answer.body.holder), mine: false };
      }
      return answer.status === 200 ? lockOf(answer.body.lock) : null;
    },
    // On leaving the page: the request outlives it (keepalive); its answer is not read.
    release: (workflow, csrf) => {
      void send(fetcher, path(workflow, "/edit-lock/release"), { method: "POST", body: "{}", keepalive: true }, csrf);
    },
  };
}

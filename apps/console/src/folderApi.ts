// Folders over flow-api (ADR 0210): the folders a person may create workflows
// in or may see, their display names, and the moves and copies of a workflow
// between them. A folder has a path ("/sales/eu"), which rights, releases and
// the history refer to and which never changes, and a display name, which the
// owner of the folder changes. flow-api checks every right again.

const API = "/api/v1";

type Fetch = (input: string, init?: RequestInit) => Promise<Response>;

/** One segment of a folder path, as flow-api's folder model takes it. */
export const FOLDER_SEGMENT = /^[a-z][a-z0-9-]{0,62}$/;

// The check folder of the smoke (ADR 0176): flow-api never lists it; the
// console drops it besides, so no choice ever offers it.
const CHECK_FOLDER = "/pruefordner";

export interface Folder {
  readonly path: string;
  /** The display name; null: the last segment of the path. */
  readonly title: string | null;
  readonly parent: string;
  readonly depth: number;
  /** The person may create workflows here. */
  readonly may_create: boolean;
  /** The person owns the folder: rename it, create folders below it. */
  readonly may_manage: boolean;
  /** Only this person reaches the folder. */
  readonly private: boolean;
  /** Whose own folder it is, for those who manage it and are not that person (ADR 0225). */
  readonly holder?: { readonly id: string; readonly name: string };
}

export interface FolderList {
  readonly folders: readonly Folder[];
  /** The person's default folder (ADR 0175), only while they may create there. */
  readonly default_folder: string | null;
  /** The person may create a folder on the top level. */
  readonly may_create_top: boolean;
}

export type Purpose = "create" | "view";

/** `detail` names the rule a refused change broke (flow-api, e.g. "binding_exists"), when there is one. */
export type Outcome = { readonly ok: true; /** A right for a group in which the directory knows nobody. */ readonly nobody?: true } | { readonly ok: false; readonly code: string; readonly text: string; readonly detail?: string };

function isFolder(raw: unknown): raw is Folder {
  const f = raw as Partial<Folder> | null;
  return (
    typeof f === "object" &&
    f !== null &&
    typeof f.path === "string" &&
    f.path.startsWith("/") &&
    (f.title === null || typeof f.title === "string") &&
    typeof f.parent === "string" &&
    typeof f.depth === "number" &&
    typeof f.may_create === "boolean" &&
    typeof f.may_manage === "boolean" &&
    typeof f.private === "boolean"
  );
}

function inCheckFolder(path: string): boolean {
  return path === CHECK_FOLDER || path.startsWith(CHECK_FOLDER + "/");
}

/** The folders of `GET /folders?for=…`; null when flow-api does not answer. */
export async function readFolders(purpose: Purpose, fetcher: Fetch = fetch): Promise<FolderList | null> {
  try {
    const answer = await fetcher(`${API}/folders?for=${purpose}`, {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
    if (answer.status !== 200) {
      return null;
    }
    const body = (await answer.json()) as Partial<Record<keyof FolderList, unknown>>;
    const folders = (Array.isArray(body.folders) ? body.folders : []).filter(isFolder).filter((f) => f.path !== "/" && !inCheckFolder(f.path));
    const wanted = typeof body.default_folder === "string" ? body.default_folder : null;
    return {
      folders,
      default_folder: folders.some((f) => f.path === wanted) ? wanted : null,
      may_create_top: body.may_create_top === true,
    };
  } catch {
    return null;
  }
}

/** The display name of a folder: its title, else its last segment with a capital. */
export function folderName(folder: Pick<Folder, "path" | "title">): string {
  if (folder.title !== null && folder.title !== "") {
    return folder.title;
  }
  const segment = folder.path.slice(folder.path.lastIndexOf("/") + 1);
  return segment === "" ? folder.path : segment.charAt(0).toUpperCase() + segment.slice(1);
}

/** `metadata.folder` of a path: "/sales/eu" is "sales/eu". */
export function toMetadata(path: string): string {
  return path.startsWith("/") ? path.slice(1) : path;
}

/** The path of `metadata.folder`: "sales/eu" is "/sales/eu"; "" stays "". */
export function toPath(folder: string): string {
  return folder === "" || folder.startsWith("/") ? folder : "/" + folder;
}

// The folder the person chose last for a new workflow, in this browser only.
const LAST = "flow.folder.last";

function storage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

export function lastFolder(store: Storage | null = storage()): string | null {
  try {
    return store?.getItem(LAST) ?? null;
  } catch {
    return null;
  }
}

export function rememberFolder(path: string, store: Storage | null = storage()): void {
  try {
    store?.setItem(LAST, path);
  } catch {
    // Without storage the next choice starts from the other rules.
  }
}

export interface Hints {
  /** `?folder=` of the address, e.g. from the library's folder. */
  readonly query?: string | null;
  readonly defaultFolder?: string | null;
  readonly lastUsed?: string | null;
}

/**
 * The folder a new workflow starts in: the folder of the address, the
 * person's default folder, the folder chosen last, the only folder, the first
 * private folder ("nur für Sie"), the first folder. Only a folder the person
 * may create workflows in counts; null when there is none.
 */
export function preselect(folders: readonly Folder[], hints: Hints = {}): string | null {
  const allowed = folders.filter((f) => f.may_create);
  const known = (path: string | null | undefined) => (path ? allowed.find((f) => f.path === toPath(path))?.path ?? null : null);
  const first = allowed[0];
  if (first === undefined) {
    return null;
  }
  return (
    known(hints.query) ??
    known(hints.defaultFolder) ??
    known(hints.lastUsed) ??
    (allowed.length === 1 ? first.path : null) ??
    allowed.find((f) => f.private)?.path ??
    first.path
  );
}

function key(): string {
  return globalThis.crypto.randomUUID();
}

async function send(method: "POST" | "PUT", path: string, body: unknown, csrf: string, fetcher: Fetch): Promise<{ readonly status: number; readonly body: Record<string, unknown> }> {
  const answer = await fetcher(API + path, {
    method,
    credentials: "same-origin",
    headers: {
      Accept: "application/json",
      "Content-Type": "application/json",
      "Idempotency-Key": key(),
      "X-Flow-CSRF": csrf,
    },
    body: JSON.stringify(body),
  });
  let parsed: unknown = {};
  try {
    parsed = await answer.json();
  } catch {
    parsed = {};
  }
  return { status: answer.status, body: typeof parsed === "object" && parsed !== null ? (parsed as Record<string, unknown>) : {} };
}

function refused(body: Record<string, unknown>): Outcome {
  return {
    ok: false,
    code: typeof body.code === "string" ? body.code : "",
    text: typeof body.title === "string" ? body.title : "",
    ...(typeof body.detail === "string" && /^[a-z_]{1,60}$/.test(body.detail) ? { detail: body.detail } : {}),
  };
}

async function outcome(call: Promise<{ readonly status: number; readonly body: Record<string, unknown> }>, ok: number): Promise<Outcome> {
  try {
    const answer = await call;
    return answer.status !== ok ? refused(answer.body) : answer.body.nobody_known === true ? { ok: true, nobody: true } : { ok: true };
  } catch {
    return { ok: false, code: "", text: "" };
  }
}

/** Create a folder ("/sales/eu") below an existing one; the owner of the parent only. */
export function createFolder(path: string, csrf: string, fetcher: Fetch = fetch): Promise<Outcome> {
  return outcome(send("POST", "/access/folders", { path }, csrf, fetcher), 201);
}

/** Change the display name of a folder; "" goes back to its last segment. The path stays. */
export function renameFolder(path: string, title: string, csrf: string, fetcher: Fetch = fetch): Promise<Outcome> {
  return outcome(send("PUT", "/access/folders/title", { path, title: title.trim() === "" ? null : title.trim() }, csrf, fetcher), 200);
}

/** Move a workflow into another folder as a draft (ADR 0156, point 8). */
export function moveWorkflow(workflow: string, folder: string, csrf: string, fetcher: Fetch = fetch): Promise<Outcome> {
  return outcome(send("POST", `/workflows/${encodeURIComponent(workflow)}/move`, { folder: toPath(folder) }, csrf, fetcher), 201);
}

/** Copy a workflow under a new name into a folder, as a draft (ADR 0114). */
export function copyWorkflow(workflow: string, newName: string, folder: string, csrf: string, fetcher: Fetch = fetch): Promise<Outcome> {
  return outcome(send("POST", `/workflows/${encodeURIComponent(workflow)}/clone`, { new_name: newName, folder: toPath(folder) }, csrf, fetcher), 201);
}

/** The roles of a folder, from the least to the most (flow-access, FolderRole). */
export const FOLDER_ROLES = ["viewer", "runner", "editor", "reviewer", "support", "owner"] as const;
export type FolderRole = (typeof FOLDER_ROLES)[number];
export type SubjectKind = "person" | "group" | "service";

/** One role one person, group or service account has in a folder. */
export interface Binding {
  readonly id: number;
  readonly kind: SubjectKind;
  /** The person's id, the group's path or the service account's name. */
  readonly subject: string;
  readonly role: FolderRole;
}

function isBinding(raw: unknown): raw is Binding {
  const b = raw as Partial<Binding> | null;
  return (
    typeof b === "object" &&
    b !== null &&
    typeof b.id === "number" &&
    (b.kind === "person" || b.kind === "group" || b.kind === "service") &&
    typeof b.subject === "string" &&
    (FOLDER_ROLES as readonly string[]).includes(String(b.role))
  );
}

/** The roles given in this folder itself; null when flow-api does not answer or refuses. */
export async function readBindings(folder: string, fetcher: Fetch = fetch): Promise<readonly Binding[] | null> {
  try {
    const answer = await fetcher(`${API}/access/bindings?folder=${encodeURIComponent(folder)}`, {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
    if (answer.status !== 200) {
      return null;
    }
    const body = (await answer.json()) as { readonly bindings?: unknown };
    return Array.isArray(body.bindings) ? body.bindings.filter(isBinding) : null;
  } catch {
    return null;
  }
}

/** Give a person or a group a role in a folder; the owner of the folder only. */
export function addBinding(folder: string, kind: "person" | "group", subject: string, role: FolderRole, csrf: string, fetcher: Fetch = fetch): Promise<Outcome> {
  return outcome(send("POST", "/access/bindings", { kind, subject, folder, role }, csrf, fetcher), 201);
}

/** Take a role away again; it ends with the person's next request. */
export function revokeBinding(id: number, csrf: string, fetcher: Fetch = fetch): Promise<Outcome> {
  return outcome(send("POST", `/access/bindings/${id}/revoke`, {}, csrf, fetcher), 200);
}

export type DesignationKind = "data_owner" | "dpo" | "works_council";

/** A person named for a slot of the release of versions, on a folder and the folders below it. */
export interface Designation {
  readonly id: number;
  readonly kind: DesignationKind;
  readonly person: string;
  readonly folder: string;
}

function isDesignation(raw: unknown): raw is Designation {
  const d = raw as Partial<Designation> | null;
  return (
    typeof d === "object" &&
    d !== null &&
    typeof d.id === "number" &&
    (d.kind === "data_owner" || d.kind === "dpo" || d.kind === "works_council") &&
    typeof d.person === "string" &&
    typeof d.folder === "string"
  );
}

/** Whether a designation on `on` holds for `folder`: on the folder itself or on one above it. */
export function reaches(on: string, folder: string): boolean {
  return on === "/" || on === folder || folder.startsWith(on + "/");
}

/** The persons named for `folder`, on it or above it; null when flow-api does not answer or refuses. */
export async function readDesignations(folder: string, fetcher: Fetch = fetch): Promise<readonly Designation[] | null> {
  try {
    const answer = await fetcher(`${API}/access/designations?folder=${encodeURIComponent(folder)}`, {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
    if (answer.status !== 200) {
      return null;
    }
    const body = (await answer.json()) as { readonly designations?: unknown };
    // flow-api also lists the folders below; they say nothing about this one.
    return Array.isArray(body.designations) ? body.designations.filter(isDesignation).filter((d) => reaches(d.folder, folder)) : null;
  } catch {
    return null;
  }
}

/** Name the person who answers for the data of a folder. */
export function addDataOwner(folder: string, person: string, csrf: string, fetcher: Fetch = fetch): Promise<Outcome> {
  return outcome(send("POST", "/access/designations", { kind: "data_owner", person, folder }, csrf, fetcher), 201);
}

export function revokeDesignation(id: number, csrf: string, fetcher: Fetch = fetch): Promise<Outcome> {
  return outcome(send("POST", `/access/designations/${id}/revoke`, {}, csrf, fetcher), 200);
}

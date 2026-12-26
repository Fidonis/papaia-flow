// The approval rules of the installation (ADR 0218) as flow-api gives and
// takes them: per level whether a version is approved before use, and who
// approves it. The document is sent whole; flow-api refuses what Flow cannot
// follow.
import type { Language } from "@papaia/kit";
import { getJson, postJson, type Fetch } from "./api";

export type Level = "G" | "T" | "H" | "K";
export type Mode = "none" | "before_use";
export type AlternativeKind = "person" | "group" | "role";
export const ROLES = ["reviewer", "data_owner", "dpo"] as const;

export interface Alternative {
  readonly kind: AlternativeKind;
  readonly id: string;
  /** The name to show: of a person, else the id. */
  readonly label: string;
}

export type Entry = readonly Alternative[];

export interface RuleRow {
  readonly level: Level;
  readonly choices: readonly Mode[];
  readonly mode: Mode;
  readonly entries: readonly Entry[];
  readonly entriesAllowed: boolean;
  readonly twoPersons: boolean;
  /** Positions (from 1) of the entries nobody known in the directory can decide. */
  readonly nobody: readonly number[];
}

export interface Rules {
  readonly version: number;
  readonly rows: readonly RuleRow[];
}

export type RulesLoaded = { readonly kind: "ok"; readonly value: Rules } | { readonly kind: "forbidden" } | { readonly kind: "unreachable" };
export type Saved = { readonly ok: true; readonly value: Rules } | { readonly ok: false; readonly text: string };

const LEVELS: readonly Level[] = ["G", "T", "H", "K"];

function isMode(value: unknown): value is Mode {
  return value === "none" || value === "before_use";
}

function alternative(raw: unknown): Alternative | null {
  const a = raw as { kind?: unknown; id?: unknown; label?: unknown } | null;
  if (typeof a !== "object" || a === null || typeof a.id !== "string" || (a.kind !== "person" && a.kind !== "group" && a.kind !== "role")) {
    return null;
  }
  return { kind: a.kind, id: a.id, label: typeof a.label === "string" && a.label !== "" ? a.label : a.id };
}

function entries(raw: unknown): Entry[] {
  if (!Array.isArray(raw)) {
    return [];
  }
  return raw.map((e) => {
    const given = (e as { alternatives?: unknown } | null)?.alternatives;
    return Array.isArray(given) ? given.map(alternative).filter((a): a is Alternative => a !== null) : [];
  });
}

function nobody(raw: unknown): number[] {
  const given = Array.isArray(raw) ? (raw as unknown[]) : [];
  return given.flatMap((e, i) => ((e as { known?: unknown } | null)?.known === false ? [i + 1] : []));
}

export function readRules(body: Record<string, unknown>): Rules | null {
  if (!Array.isArray(body.rows)) {
    return null;
  }
  const rows: RuleRow[] = [];
  for (const raw of body.rows as unknown[]) {
    const r = raw as Record<string, unknown> | null;
    if (typeof r !== "object" || r === null || !LEVELS.includes(r.level as Level) || !isMode(r.mode)) {
      return null;
    }
    rows.push({
      level: r.level as Level,
      choices: Array.isArray(r.choices) ? r.choices.filter(isMode) : [r.mode],
      mode: r.mode,
      entries: entries(r.entries),
      entriesAllowed: r.entries_allowed === true,
      twoPersons: r.two_persons === true,
      nobody: nobody(r.entries),
    });
  }
  return rows.length === LEVELS.length ? { version: typeof body.version === "number" ? body.version : 0, rows } : null;
}

/** The document flow-api stores: only what differs from the fixed rules. */
export function documentOf(rows: readonly RuleRow[]): Record<string, unknown> {
  const tiers: Record<string, unknown> = {};
  for (const row of rows) {
    const named = row.mode === "before_use" && row.entriesAllowed ? row.entries.filter((e) => e.length > 0) : [];
    if (row.entriesAllowed && (row.mode === "none" || named.length > 0)) {
      tiers[row.level] = {
        mode: row.mode,
        ...(named.length > 0 ? { entries: named.map((e) => ({ alternatives: e.map((a) => ({ kind: a.kind, id: a.id })) })) } : {}),
      };
    }
  }
  return Object.keys(tiers).length > 0 ? { tiers } : {};
}

export async function approvalRules(lang: Language, fetcher?: Fetch): Promise<RulesLoaded> {
  try {
    const answer = await getJson("/api/v1/approval-rules", fetcher, lang);
    if (answer.status === 403) {
      return { kind: "forbidden" };
    }
    const value = answer.status === 200 ? readRules(answer.body) : null;
    return value === null ? { kind: "unreachable" } : { kind: "ok", value };
  } catch {
    return { kind: "unreachable" };
  }
}

export async function saveApprovalRules(rows: readonly RuleRow[], csrf: string, lang: Language, fetcher?: Fetch): Promise<Saved> {
  try {
    const answer = await postJson("/api/v1/approval-rules", { document: documentOf(rows) }, csrf, undefined, fetcher, lang);
    const value = answer.status === 200 ? readRules(answer.body) : null;
    if (value !== null) {
      return { ok: true, value };
    }
    const cause = typeof answer.body.cause === "string" ? answer.body.cause : "";
    return { ok: false, text: typeof answer.body.title === "string" ? [answer.body.title, cause].filter(Boolean).join(" ") : "" };
  } catch {
    return { ok: false, text: "" };
  }
}

// Who an author names as deciding or told (round 2, no. 4): persons by
// display name, groups as the draft check knows them. The draft keeps the
// person's id; the console only shows names (`GET /api/v1/editor/directory`).
import { getJson, type Fetch } from "./api";

export interface Found {
  /** What is stored: a person id or a group name. */
  readonly id: string;
  /** What is shown: the name with a hint of the login, or the group name. */
  readonly display: string;
}

export type PrincipalKind = "persons" | "groups";

export interface Directory {
  /** Up to 20 matches of at least two characters; [] when flow-api does not answer. */
  readonly search: (kind: PrincipalKind, text: string) => Promise<Found[]>;
  /** The display names of stored person ids; ids without one are absent. */
  readonly names: (ids: readonly string[]) => Promise<Found[]>;
}

const PATH = "/api/v1/editor/directory";
const TEXT = /^.{2,64}$/su;
const ID = /^[^,\s]{1,128}$/u;

function found(value: unknown): Found | null {
  if (typeof value !== "object" || value === null) {
    return null;
  }
  const row = value as Record<string, unknown>;
  return typeof row.id === "string" && typeof row.display === "string" && row.display.trim() !== ""
    ? { id: row.id, display: row.display.slice(0, 200) }
    : null;
}

async function ask(path: string, fetcher: Fetch): Promise<Record<string, unknown> | null> {
  try {
    const answer = await getJson(path, fetcher);
    return answer.status === 200 ? answer.body : null;
  } catch {
    return null;
  }
}

export function directoryWith(fetcher: Fetch = fetch): Directory {
  return {
    search: async (kind, text) => {
      const q = text.trim();
      if (!TEXT.test(q)) {
        return [];
      }
      const body = await ask(`${PATH}?kind=${kind}&q=${encodeURIComponent(q)}`, fetcher);
      if (body === null) {
        return [];
      }
      if (kind === "groups") {
        const groups = Array.isArray(body.groups) ? body.groups : [];
        return groups.filter((g): g is string => typeof g === "string" && g !== "").map((g) => ({ id: g, display: g }));
      }
      return (Array.isArray(body.persons) ? body.persons : []).map(found).filter((f): f is Found => f !== null);
    },
    names: async (ids) => {
      const wanted = [...new Set(ids.filter((i) => ID.test(i)))].slice(0, 50);
      if (wanted.length === 0) {
        return [];
      }
      const body = await ask(`${PATH}?kind=persons&ids=${wanted.map(encodeURIComponent).join(",")}`, fetcher);
      return body === null ? [] : (Array.isArray(body.persons) ? body.persons : []).map(found).filter((f): f is Found => f !== null);
    },
  };
}

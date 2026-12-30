// The names of the building blocks for the run view: a step without a title
// is named as on the editor's canvas, by its block in the catalogue
// ("Datei schreiben"), not by its id ("ablegen"). Locked blocks keep their
// names: a run of an older version may use a block the person may no
// longer insert. Without the catalogue the run view names steps by their id.

import type { Language } from "@papaia/kit";
import { getJson, type Fetch } from "./api";
import { readCatalogue } from "./editor/catalog";

/** The name of a block by its type (`files/write_file@1`); undefined for one the catalogue does not list. */
export type BlockNames = (type: string) => string | undefined;

export const NO_NAMES: BlockNames = () => undefined;

export async function readBlockNames(lang: Language, fetcher: Fetch = fetch): Promise<BlockNames> {
  const answer = await getJson("/api/v1/catalogue", fetcher, lang);
  if (answer.status !== 200) {
    return NO_NAMES;
  }
  let entries;
  try {
    entries = readCatalogue(answer.body);
  } catch {
    return NO_NAMES;
  }
  const byType = new Map<string, string>();
  // A run of an older version names an older revision of the block (`@1`): its name stays the same.
  const byName = new Map<string, string>();
  for (const entry of entries) {
    const name = entry.title[lang];
    byType.set(entry.type, name);
    const bare = entry.type.split("@")[0] ?? entry.type;
    if (!byName.has(bare)) {
      byName.set(bare, name);
    }
  }
  return (type) => byType.get(type) ?? byName.get(type.split("@")[0] ?? type);
}

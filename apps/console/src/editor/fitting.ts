// Which blocks fit the workflow as it stands (editor feedback of 2026-12-25,
// no. 4): a block that reads a file is of no use while no trigger and no
// step brings one, and a block that works on data of an earlier step is of
// no use in an empty workflow. Such blocks are not hidden for good: the
// palette and the block choice list them below the others, under "Weitere
// Bausteine", with what is missing, and they can still be taken.
//
// The rule is read from the catalogue, with nothing kept by hand: a block
// reads (`effect: read`) and takes a file (`artifact`); when it also takes
// text, any data will do. What the draft brings is read from the outputs of
// its triggers and steps (`draftGives`). The whole draft counts, not only
// the steps before the place of insertion.
import { draftGives } from "./form";
import type { BlockChoice, Definition } from "./structure";

/** What a block needs from the workflow before it is of use. */
export type Need = "file" | "data";

export interface Later {
  readonly block: BlockChoice;
  readonly need: Need;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** What the block needs, or null when it can stand anywhere. */
export function needOf(block: BlockChoice): Need | null {
  if (block.kind !== "step" || block.effect !== "read" || !isRecord(block.schema)) {
    return null;
  }
  const fields = block.schema.properties;
  if (!isRecord(fields) || !isRecord(fields.artifact)) {
    return null;
  }
  return isRecord(fields.text) ? "data" : "file";
}

/** The blocks that fit the draft now, and the ones that need something first. */
export function fitting(blocks: readonly BlockChoice[], definition: Definition): { readonly now: BlockChoice[]; readonly later: Later[] } {
  const gives = draftGives(definition, blocks);
  const now: BlockChoice[] = [];
  const later: Later[] = [];
  for (const block of blocks) {
    const need = needOf(block);
    if (need === null || gives.file || (need === "data" && gives.data)) {
      now.push(block);
    } else {
      later.push({ block, need });
    }
  }
  return { now, later };
}

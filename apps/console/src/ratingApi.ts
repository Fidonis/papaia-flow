// The rating of the result of a run (ADR 0245): one per run, without a
// person. flow-api says whether the run can be rated; without a receiver of
// ratings none can, and the page shows nothing.
import type { Language } from "@papaia/kit";
import { getJson, putJson, type Fetch } from "./api";

export type Thumb = "up" | "down";
/** The thumb of a run that can be rated; null without one. */
export interface Rating {
  readonly thumb: Thumb | null;
}

function address(runId: number): string {
  return `/api/v1/runs/${runId}/rating`;
}

function read(body: Record<string, unknown>): Rating | null {
  if (body.rateable !== true) {
    return null;
  }
  return { thumb: body.rating === "up" || body.rating === "down" ? body.rating : null };
}

/** null: nothing to rate, or flow-api gives no answer. */
export async function readRating(runId: number, fetcher?: Fetch): Promise<Rating | null> {
  const answer = await getJson(address(runId), fetcher);
  return answer.status === 200 ? read(answer.body) : null;
}

/** "gone": the run can no longer be rated, such as after the traces were switched off. */
export async function saveRating(runId: number, thumb: Thumb | null, csrf: string, fetcher?: Fetch): Promise<Rating | "failed" | "gone"> {
  const answer = await putJson(address(runId), { rating: thumb ?? "withdrawn" }, csrf, fetcher);
  if (answer.status === 404) {
    return "gone";
  }
  return (answer.status === 200 ? read(answer.body) : null) ?? "failed";
}

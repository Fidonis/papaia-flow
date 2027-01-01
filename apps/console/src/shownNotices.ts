// Which notices of debug a person has had before their eyes on this page (ADR
// 0246). Every change the page sends names them; flow-control records content
// only if they cover each release the input can reach. A page that was opened
// before, one of an older version or one whose notice was cut off names none.

export const NOTICE_HEADER = "X-Flow-Debug-Notice";

/** The notices that were seen, each with the element that shows them. */
const seen = new Map<Element, readonly number[]>();

/** `shows` has shown the notices `ids` long enough; none takes them away. */
export function setSeen(shows: Element, ids: readonly number[]): void {
  if (ids.length === 0) {
    seen.delete(shows);
  } else {
    seen.set(shows, ids);
  }
}

/** As it is right now: a notice that was seen may be covered, but it has to be on the
 * page still, and not hidden in it. */
export function noticeHeaders(): Record<string, string> {
  const there = [...seen].filter(([shows]) => shows.isConnected && shows.getClientRects().length > 0);
  const ids = [...new Set(there.flatMap(([, numbers]) => numbers))];
  return ids.length === 0 ? {} : { [NOTICE_HEADER]: ids.join(",") };
}

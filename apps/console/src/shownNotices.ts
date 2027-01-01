// Which notices of debug a person has had before their eyes on this page (ADR
// 0246). Every change the page sends names them; flow-control records content
// only if they cover each release the input can reach. A page that was opened
// before, one of an older version or one whose notice was cut off names none.

export const NOTICE_HEADER = "X-Flow-Debug-Notice";

const seen = new Map<object, readonly number[]>();

/** `holder` shows the notices `ids` now; none takes them away. */
export function setSeen(holder: object, ids: readonly number[]): void {
  if (ids.length === 0) {
    seen.delete(holder);
  } else {
    seen.set(holder, ids);
  }
}

export function noticeHeaders(): Record<string, string> {
  const ids = [...new Set([...seen.values()].flat())];
  return ids.length === 0 ? {} : { [NOTICE_HEADER]: ids.join(",") };
}

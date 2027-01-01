// Calls of the console to flow-api under its own origin. The session cookie
// stays HttpOnly; a writing call carries the synchronizer token of the
// session and an idempotency key, so a double click starts nothing twice.

import { noticeHeaders } from "./shownNotices";

export type Fetch = (input: string, init?: RequestInit) => Promise<Response>;

export interface Answer {
  readonly status: number;
  readonly body: Record<string, unknown>;
}

const UNREACHABLE: Answer = { status: 0, body: {} };

async function answer(call: Promise<Response>): Promise<Answer> {
  let response: Response;
  try {
    response = await call;
  } catch {
    return UNREACHABLE;
  }
  let body: unknown = {};
  try {
    body = await response.json();
  } catch {
    body = {};
  }
  const plain = typeof body === "object" && body !== null && !Array.isArray(body);
  return { status: response.status, body: plain ? (body as Record<string, unknown>) : {} };
}

/** Headers of every call; `lang` asks flow-api for its texts in the page's language. */
function accept(lang: string | undefined): Record<string, string> {
  return lang === undefined ? { Accept: "application/json" } : { Accept: "application/json", "Accept-Language": lang };
}

export function getJson(path: string, fetcher: Fetch = fetch, lang?: string): Promise<Answer> {
  return answer(fetcher(path, { credentials: "same-origin", headers: accept(lang) }));
}

export function postJson(
  path: string,
  body: unknown,
  csrf: string,
  key: string = crypto.randomUUID(),
  fetcher: Fetch = fetch,
  lang?: string,
): Promise<Answer> {
  return answer(
    fetcher(path, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        ...accept(lang),
        "Content-Type": "application/json",
        "X-Flow-CSRF": csrf,
        "Idempotency-Key": key,
        ...noticeHeaders(),
      },
      body: JSON.stringify(body),
    }),
  );
}

/** A change that says the same when it is sent twice; it carries no idempotency key. */
export function putJson(path: string, body: unknown, csrf: string, fetcher: Fetch = fetch, lang?: string): Promise<Answer> {
  return answer(
    fetcher(path, {
      method: "PUT",
      credentials: "same-origin",
      headers: { ...accept(lang), "Content-Type": "application/json", "X-Flow-CSRF": csrf },
      body: JSON.stringify(body),
    }),
  );
}

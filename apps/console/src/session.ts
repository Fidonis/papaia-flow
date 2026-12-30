// The console's session lives in flow-api (backend for frontend, FL-01): the
// browser holds only an HttpOnly cookie, never a token. This module reads who
// is signed in; it never sees or stores a token. Signing out is the form of
// the kit frame's account menu (ADR 0148).

export type SessionState =
  | {
      readonly kind: "signed-in";
      readonly name: string;
      /** The account name; the display name does not tell two persons apart. */
      readonly user?: string;
      readonly roles: readonly string[];
      readonly csrf: string;
      readonly contact?: string | null;
    }
  | {
      readonly kind: "no-access";
      readonly name: string;
      readonly contact: string | null;
      readonly reference: string;
      readonly csrf: string;
    }
  | { readonly kind: "signed-out" }
  | { readonly kind: "unreachable" };

type Fetch = (input: string, init?: RequestInit) => Promise<Response>;

const MAX_TEXT = 200;

function plain(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 && value.length <= MAX_TEXT ? value : null;
}

/** Who is signed in, from `GET /auth/session`. */
export async function readSession(fetcher: Fetch = fetch): Promise<SessionState> {
  let answer: Response;
  try {
    answer = await fetcher("/auth/session", { credentials: "same-origin", headers: { Accept: "application/json" } });
  } catch {
    return { kind: "unreachable" };
  }
  if (answer.status === 401) {
    return { kind: "signed-out" };
  }
  if (answer.status !== 200 && answer.status !== 403) {
    return { kind: "unreachable" };
  }
  let body: Record<string, unknown>;
  try {
    body = (await answer.json()) as Record<string, unknown>;
  } catch {
    return { kind: "unreachable" };
  }
  const name = plain(body.name);
  const csrf = plain(body.csrf);
  if (name === null || csrf === null) {
    return { kind: "unreachable" };
  }
  if (answer.status === 403) {
    return { kind: "no-access", name, contact: plain(body.contact), reference: plain(body.correlation_id) ?? "", csrf };
  }
  const roles = Array.isArray(body.roles) ? body.roles.filter((r): r is string => typeof r === "string") : [];
  const user = plain(body.user);
  return { kind: "signed-in", name, ...(user === null ? {} : { user }), roles, csrf, contact: plain(body.contact) };
}

/** Where the browser goes to sign in, coming back to `here` afterwards. */
export function signInAddress(here: Location = window.location): string {
  return "/auth/login?return_to=" + encodeURIComponent(here.pathname + here.search);
}

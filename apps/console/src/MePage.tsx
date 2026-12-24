// "Mein Bereich" of the standalone edition (FL-28; FLO-12-A4, FLO-02-A6):
// the account menu of the frame links /me when there is no platform. The page
// shows the settings Flow declares for the personal area, the same that Me
// shows in the stack: the notification channels and the deputies. Beside them
// the delegation of the person and the workflows that start by themselves
// under the person's account (ADR 0214). The person
// is the one of the session; flow-api never takes it from the request.
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { classes, type Language } from "@papaia/kit";
import { getJson, type Answer, type Fetch } from "./api";
import { text, type TextKey } from "./i18n";
import { Alert, Card, Dl, Empty, Grid, Loading, Message } from "./kit";

export interface Channel {
  readonly value: string;
  readonly title: string;
}

export interface MySettings {
  /** null when the platform decides the channels (the group is left out). */
  readonly notifications: {
    readonly etag: string;
    readonly values: Readonly<Record<string, unknown>>;
    readonly channels: readonly string[];
    readonly options: readonly Channel[];
  } | null;
  readonly deputies: number;
}

const MAX = 200;
// The grant page of the delegation at the holder (ADR 0139).
const GRANT_PAGE = "/delegation";
const EDIT_NAME = /^[a-z][a-z0-9-]{0,62}$/;

export interface OwnerWorkflow {
  readonly workflow: string;
  readonly title: string;
}

export interface MyDelegation {
  /** The latest end of the active delegation, null when there is none. */
  readonly until: Date | null;
  readonly workflows: readonly OwnerWorkflow[];
}

/** The active delegation of `GET /me/delegations` and the rows of `GET /me/owner-workflows`. */
export function readMyDelegation(delegations: Record<string, unknown>, owned: Record<string, unknown>): MyDelegation {
  const rows = Array.isArray(delegations.delegations) ? delegations.delegations : [];
  const active = rows.map(record).find((d) => d?.state === "active");
  const end = str(active?.max_expires_at);
  const until = end === null ? null : new Date(end);
  const listed = Array.isArray(owned.workflows) ? owned.workflows : [];
  return {
    until: until === null || Number.isNaN(until.getTime()) ? null : until,
    workflows: listed.flatMap((raw) => {
      const w = record(raw);
      const workflow = str(w?.workflow);
      return workflow === null || !EDIT_NAME.test(workflow) ? [] : [{ workflow, title: str(w?.title) ?? workflow }];
    }),
  };
}

type DelegationState = { readonly kind: "ok"; readonly value: MyDelegation } | { readonly kind: "failed" } | null;

async function loadDelegation(lang: Language, fetcher?: Fetch): Promise<DelegationState> {
  const [delegations, owned] = await Promise.all([
    getJson("/api/v1/me/delegations", fetcher, lang),
    getJson("/api/v1/me/owner-workflows", fetcher, lang),
  ]);
  return delegations.status === 200 && owned.status === 200
    ? { kind: "ok", value: readMyDelegation(delegations.body, owned.body) }
    : { kind: "failed" };
}

function DelegationCard({ lang, fetcher }: { readonly lang: Language; readonly fetcher?: Fetch }) {
  const [state, setState] = useState<DelegationState>(null);
  useEffect(() => {
    void loadDelegation(lang, fetcher).then(setState);
  }, [lang, fetcher]);
  const title = text(lang, "me.delegation");
  if (state === null) {
    return (
      <Card title={title} id="me-delegation" level={2}>
        <Loading lang={lang} />
      </Card>
    );
  }
  if (state.kind !== "ok") {
    return (
      <Card title={title} id="me-delegation" level={2}>
        <p>{text(lang, "me.delegationFailed")}</p>
      </Card>
    );
  }
  const { until, workflows } = state.value;
  const date = until?.toLocaleDateString(lang, { dateStyle: "long" });
  return (
    <Card title={title} id="me-delegation" level={2}>
      <p>{date === undefined ? text(lang, "me.delegationNone") : text(lang, "me.delegationUntil", { date })}</p>
      <h3>{text(lang, "me.ownerWorkflows")}</h3>
      {workflows.length === 0 ? (
        <p>{text(lang, "me.ownerNone")}</p>
      ) : (
        <ul>
          {workflows.map((w) => (
            <li key={w.workflow}>
              <a href={`/workflows/${w.workflow}/edit`}>{w.title}</a>
            </li>
          ))}
        </ul>
      )}
      <div className={classes.formActions}>
        <a className={classes.btn} href={GRANT_PAGE} data-pk-variant={date === undefined ? "primary" : undefined}>
          {text(lang, date === undefined ? "me.delegationGrant" : "me.delegationRenew")}
        </a>
      </div>
    </Card>
  );
}
const TAG = /^"[0-9a-f]{1,64}"$/;

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

function str(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 && value.length <= MAX ? value : null;
}

export function readMySettings(body: Record<string, unknown>, lang: Language): MySettings {
  const groups = record(body.groups);
  const group = record(groups?.notifications);
  const values = record(group?.values);
  const etag = str(group?.etag);
  const options = record(record(group?.runtime)?.options);
  const offered = Array.isArray(options?.channels) ? options.channels : [];
  const deputies = record(groups?.deputies);
  return {
    notifications:
      group === null || values === null || etag === null || !TAG.test(etag)
        ? null
        : {
            etag,
            values,
            channels: Array.isArray(values.channels) ? values.channels.filter((c): c is string => typeof c === "string") : [],
            options: offered.flatMap((raw) => {
              const o = record(raw);
              const value = str(o?.value);
              const title = str(record(o?.title)?.[lang]) ?? value;
              return value === null || title === null ? [] : [{ value, title }];
            }),
          },
    deputies: typeof deputies?.count === "number" ? deputies.count : 0,
  };
}

type State = { readonly kind: "ok"; readonly value: MySettings } | { readonly kind: "failed" } | null;

async function load(lang: Language, fetcher?: Fetch): Promise<State> {
  const answer = await getJson("/api/v1/me/settings", fetcher, lang);
  return answer.status === 200 ? { kind: "ok", value: readMySettings(answer.body, lang) } : { kind: "failed" };
}

async function save(
  values: Readonly<Record<string, unknown>>,
  etag: string,
  csrf: string,
  lang: Language,
  fetcher: Fetch = fetch,
): Promise<Answer> {
  try {
    const response = await fetcher("/api/v1/me/settings/notifications", {
      method: "PUT",
      credentials: "same-origin",
      headers: {
        Accept: "application/json",
        "Accept-Language": lang,
        "Content-Type": "application/json",
        "If-Match": etag,
        "X-Flow-CSRF": csrf,
        "Idempotency-Key": crypto.randomUUID(),
      },
      body: JSON.stringify(values),
    });
    return { status: response.status, body: {} };
  } catch {
    return { status: 0, body: {} };
  }
}

export function MePage({ lang, csrf, fetcher }: { readonly lang: Language; readonly csrf: string; readonly fetcher?: Fetch }) {
  const [state, setState] = useState<State>(null);
  const [chosen, setChosen] = useState<readonly string[]>([]);
  const [said, setSaid] = useState<"saved" | "stale" | "failed" | null>(null);
  const reload = useCallback(() => {
    void load(lang, fetcher).then((next) => {
      setState(next);
      if (next?.kind === "ok" && next.value.notifications !== null) {
        setChosen(next.value.notifications.channels);
      }
    });
  }, [lang, fetcher]);
  useEffect(reload, [reload]);
  if (state === null) {
    return <Loading lang={lang} />;
  }
  if (state.kind !== "ok") {
    return (
      <Alert tone="error">
        <Message>{text(lang, "unreachable.text")}</Message>
      </Alert>
    );
  }
  const group = state.value.notifications;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (group === null) {
      return;
    }
    void save({ ...group.values, channels: chosen }, group.etag, csrf, lang, fetcher).then((answer) => {
      setSaid(answer.status === 200 ? "saved" : answer.status === 412 ? "stale" : "failed");
      reload();
    });
  };
  return (
    <Grid>
      <Card title={text(lang, "me.notifications")} id="me-notifications" level={2} foot={text(lang, "me.same")}>
        {group === null ? (
          <p>{text(lang, "me.platformDecides")}</p>
        ) : group.options.length === 0 ? (
          <Empty text={text(lang, "me.noChannels")} symbol="bell" />
        ) : (
          <form onSubmit={submit}>
            <fieldset>
              <legend>{text(lang, "me.channels")}</legend>
              {group.options.map((o) => (
                <div key={o.value} className={classes.field}>
                  <label>
                    <input
                      type="checkbox"
                      checked={chosen.includes(o.value)}
                      onChange={(e) => setChosen(e.target.checked ? [...chosen, o.value] : chosen.filter((c) => c !== o.value))}
                    />{" "}
                    {o.title}
                  </label>
                </div>
              ))}
            </fieldset>
            {said !== null && (
              <Alert tone={said === "saved" ? "success" : "error"}>
                <Message>{text(lang, `me.${said}` as TextKey)}</Message>
              </Alert>
            )}
            <div className={classes.formActions}>
              <button type="submit" className={classes.btn} data-pk-variant="primary">
                {text(lang, "me.save")}
              </button>
            </div>
          </form>
        )}
      </Card>
      <Card title={text(lang, "me.deputies")} id="me-deputies" level={2}>
        <Dl items={[[text(lang, "me.deputiesCount"), String(state.value.deputies)]]} />
      </Card>
      <DelegationCard lang={lang} fetcher={fetcher} />
    </Grid>
  );
}

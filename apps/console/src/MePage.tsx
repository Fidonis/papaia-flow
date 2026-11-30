// "Mein Bereich" of the standalone edition (FL-28; FLO-12-A4, FLO-02-A6):
// the account menu of the frame links /me when there is no platform. The page
// shows the settings Flow declares for the personal area, the same that Me
// shows in the stack: the notification channels and the deputies. The person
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
    </Grid>
  );
}

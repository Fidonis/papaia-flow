// Administration pages of Flow (FL-10; FLO-12): "Dienstkonten" and
// "Einstellungen" with the connected services and the settings of a release
// in force (FLO-58-A2). flow-api lets only flow-admin
// read them; anyone else gets 403 there and "Kein Zugang" here (FLO-12-A5).
// The console never decides access from the roles it was told.
import { useEffect, useMemo, useState } from "react";
import { classes, type Language } from "@papaia/kit";
import type { Fetch } from "./api";
import { ApprovalRulesCard } from "./ApprovalRules";
import { text } from "./i18n";
import type { TextKey } from "./i18n";
import { Alert, Badge, ButtonLink, Card, Dl, Empty, Loading, Message, Section, StatePage, type Tone } from "./kit";
import { TraceModeCard } from "./TraceMode";
import { AccountUseDialog, accountRightOps, type AccountRightOps } from "./ServiceAccountUse";
import { serviceAccounts, settings, type Loaded, type ServiceAccount, type Settings } from "./startApi";

function useLoaded<T>(load: () => Promise<Loaded<T>>): Loaded<T> | null {
  const [state, setState] = useState<Loaded<T> | null>(null);
  useEffect(() => {
    void load().then(setState);
  }, [load]);
  return state;
}

export function Refused({ lang, state }: { readonly lang: Language; readonly state: Loaded<unknown> | null }) {
  if (state === null) {
    return <Loading lang={lang} />;
  }
  if (state.kind === "forbidden") {
    return (
      <StatePage lang={lang} role="alert" lines={[text(lang, "admin.noAccessText")]}>
        <h2>{text(lang, "admin.noAccess")}</h2>
      </StatePage>
    );
  }
  return (
    <Alert tone="error">
      <Message>{text(lang, "unreachable.text")}</Message>
    </Alert>
  );
}

function list(values: readonly string[]): string {
  return values.length === 0 ? "–" : values.join(", ");
}

export interface AdminProps {
  readonly lang: Language;
  readonly fetcher?: Fetch;
}

export interface ServiceAccountsProps extends AdminProps {
  /** The session's CSRF token; without it the page only lists. */
  readonly csrf?: string | undefined;
  readonly rightOps?: (csrf: string) => AccountRightOps;
}

export function ServiceAccountsPage({ lang, fetcher, csrf, rightOps = accountRightOps }: ServiceAccountsProps) {
  const [load] = useState(() => () => serviceAccounts(fetcher));
  const state = useLoaded<ServiceAccount[]>(load);
  const ops = useMemo(() => (csrf === undefined ? null : rightOps(csrf)), [csrf, rightOps]);
  // The account whose rights of use are open.
  const [using, setUsing] = useState<string | null>(null);
  if (state === null || state.kind !== "ok") {
    return <Refused lang={lang} state={state} />;
  }
  return (
    <Section title={text(lang, "admin.accounts.title")} id="accounts-heading">
      {state.value.length === 0 ? (
        <Empty text={text(lang, "admin.accounts.empty")} symbol="user" />
      ) : (
        <div className={classes.tableScroll} tabIndex={0} aria-label={text(lang, "admin.accounts.title")}>
          <table className={classes.table}>
            <thead>
              <tr>
                <th scope="col">{text(lang, "admin.accounts.name")}</th>
                <th scope="col">{text(lang, "admin.accounts.purpose")}</th>
                <th scope="col">{text(lang, "admin.accounts.responsible")}</th>
                <th scope="col">{text(lang, "admin.accounts.targets")}</th>
                <th scope="col">{text(lang, "admin.accounts.workflows")}</th>
                {ops !== null && <th scope="col">{text(lang, "admin.accounts.use")}</th>}
              </tr>
            </thead>
            <tbody>
              {state.value.map((a) => (
                <tr key={a.account}>
                  <td>{a.account}</td>
                  <td>{a.purpose}</td>
                  <td>{list(a.responsible)}</td>
                  <td>{list(a.targets)}</td>
                  <td>{list(a.workflows)}</td>
                  {ops !== null && (
                    <td>
                      <button type="button" className={classes.btn} data-pk-variant="secondary" aria-label={text(lang, "admin.accounts.useOf", { account: a.account })} onClick={() => setUsing(a.account)}>
                        {text(lang, "admin.accounts.useOpen")}
                      </button>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {ops !== null && using !== null && <AccountUseDialog lang={lang} account={using} ops={ops} close={() => setUsing(null)} />}
    </Section>
  );
}

export interface SettingsProps extends AdminProps {
  /** The session's CSRF token; without it the approval rules only show. */
  readonly csrf?: string | undefined;
}

/** The tone of a service's state badge, here and on the page of the services. */
export const SERVICE_TONES: Readonly<Record<string, Tone>> = {
  connected: "success",
  disturbed: "error",
  not_connected: "neutral",
  not_configured: "warning",
  absent: "neutral",
};

export function SettingsPage({ lang, fetcher, csrf }: SettingsProps) {
  const [load] = useState(() => () => settings(lang, fetcher));
  const state = useLoaded<Settings>(load);
  if (state === null || state.kind !== "ok") {
    return <Refused lang={lang} state={state} />;
  }
  // The composed page "settings" of the kit: the groups as cards; the
  // person's own settings are Mein Bereich's, named in the foot.
  return (
    <div className="flow-settings">
      <Card
        title={text(lang, "admin.settings.services")}
        id="settings-services"
        level={2}
        foot={text(lang, "admin.settings.personal")}
        action={<ButtonLink href="/admin/settings/services">{text(lang, "admin.settings.details")}</ButtonLink>}
      >
        {state.value.suite && <p>{text(lang, "admin.settings.suite")}</p>}
        {state.value.services.length === 0 ? (
          // In the suite the sentence above stands for the services of the platform.
          state.value.suite ? null : (
            <Empty text={text(lang, "admin.settings.none")} symbol="data" />
          )
        ) : (
          <ul className="flow-settings-services" aria-label={text(lang, "admin.settings.services")}>
            {state.value.services.map((s) =>
              s.name === null || s.state === null ? (
                <li key={s.id}>
                  <span className="flow-settings-service">{s.text}</span>
                </li>
              ) : (
                <li key={s.id} data-service={s.id}>
                  <span className="flow-settings-service">
                    {s.name}
                    {s.note !== "" && <span className="flow-settings-note">{s.note}</span>}
                  </span>
                  <Badge text={text(lang, `admin.services.state.${s.state}` as TextKey)} tone={SERVICE_TONES[s.state] ?? "neutral"} />
                </li>
              ),
            )}
          </ul>
        )}
      </Card>
      <Card title={text(lang, "admin.approvals.title")} id="settings-approvals" foot={text(lang, "admin.approvals.source")}>
        <Dl
          items={[
            [text(lang, "admin.approvals.fourEyes"), text(lang, state.value.approvals.fourEyes ? "admin.approvals.on" : "admin.approvals.off")],
            [
              text(lang, "admin.approvals.releaseAtInstall"),
              text(lang, state.value.approvals.releaseAtInstall ? "admin.approvals.on" : "admin.approvals.off"),
            ],
          ]}
        />
      </Card>
      <ApprovalRulesCard lang={lang} csrf={csrf} fetcher={fetcher} />
      <TraceModeCard lang={lang} csrf={csrf} fetcher={fetcher} />
    </div>
  );
}

// Who may use a service account (FL-14, ADR 0152): the administration page
// lists the accounts; "Nutzung verwalten" opens who may name the account as the
// identity of a workflow and who answers for it in releases, gives the use
// to a person or a group chosen by name and takes it away again. Until now
// only `POST /service-accounts/{account}/rights` did this, and an author
// without the right could build no workflow with a service account.
import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { getJson, postJson, type Fetch } from "./api";
import { directoryWith, type Directory } from "./directoryApi";
import { text, type TextKey } from "./i18n";
import { Alert, Dialog, Message } from "./kit";
import { PrincipalInput } from "./PrincipalInput";

export type AccountRightKind = "use" | "assign";

/** One right on a service account. */
export interface AccountRight {
  readonly id: number;
  readonly right: AccountRightKind;
  readonly kind: "person" | "group" | "service";
  /** The person's id, the group's path or the service identity. */
  readonly subject: string;
}

export type Changed = { readonly ok: true } | { readonly ok: false; readonly text: string };

/** What the dialog reads and changes over flow-api. */
export interface AccountRightOps {
  readonly list: (account: string) => Promise<readonly AccountRight[] | null>;
  readonly grant: (account: string, right: AccountRightKind, kind: "person" | "group", subject: string) => Promise<Changed>;
  readonly revoke: (id: number) => Promise<Changed>;
}

function isRight(raw: unknown): raw is AccountRight {
  const r = raw as Partial<AccountRight> | null;
  return (
    typeof r === "object" &&
    r !== null &&
    typeof r.id === "number" &&
    (r.right === "use" || r.right === "assign") &&
    (r.kind === "person" || r.kind === "group" || r.kind === "service") &&
    typeof r.subject === "string"
  );
}

function changed(status: number, wanted: number, body: Record<string, unknown>): Changed {
  return status === wanted ? { ok: true } : { ok: false, text: typeof body.title === "string" ? body.title : "" };
}

/** The calls of flow-api with the session's CSRF token. */
export function accountRightOps(csrf: string, fetcher: Fetch = fetch): AccountRightOps {
  const send = async (path: string, body: unknown, wanted: number): Promise<Changed> => {
    try {
      const answer = await postJson(path, body, csrf, undefined, fetcher);
      return changed(answer.status, wanted, answer.body);
    } catch {
      return { ok: false, text: "" };
    }
  };
  return {
    list: async (account) => {
      try {
        const answer = await getJson(`/api/v1/service-accounts/${encodeURIComponent(account)}/rights`, fetcher);
        const rights = answer.status === 200 ? answer.body.rights : null;
        return Array.isArray(rights) ? rights.filter(isRight) : null;
      } catch {
        return null;
      }
    },
    grant: (account, right, kind, subject) => send(`/api/v1/service-accounts/${encodeURIComponent(account)}/rights`, { right, kind, subject }, 201),
    revoke: (id) => send(`/api/v1/service-account-rights/${id}/revoke`, {}, 200),
  };
}

export interface AccountUseDialogProps {
  readonly lang: Language;
  readonly account: string;
  readonly ops: AccountRightOps;
  readonly close: () => void;
  readonly directory?: Directory | undefined;
}

type Notice = { readonly tone: "success" | "error"; readonly text: string };

function refusal(lang: Language, outcome: Changed): string {
  return outcome.ok || outcome.text === "" ? text(lang, "unreachable.text") : outcome.text;
}

export function AccountUseDialog({ lang, account, ops, close, directory: given }: AccountUseDialogProps): ReactElement {
  const directory = useRef(given ?? directoryWith()).current;
  // null: still reading; "failed": flow-api did not answer.
  const [rights, setRights] = useState<readonly AccountRight[] | "failed" | null>(null);
  const [names, setNames] = useState<ReadonlyMap<string, string>>(new Map());
  const [right, setRight] = useState<AccountRightKind>("use");
  const [kind, setKind] = useState<"person" | "group">("person");
  const [subject, setSubject] = useState("");
  const [notice, setNotice] = useState<Notice | null>(null);
  const [busy, setBusy] = useState(false);
  const [asking, setAsking] = useState<number | null>(null);
  // A new field after each right given: the name shown starts empty again.
  const [round, setRound] = useState(0);

  const load = useCallback(async () => {
    const rows = await ops.list(account);
    setRights(rows ?? "failed");
    const persons = (rows ?? []).filter((r) => r.kind === "person").map((r) => r.subject);
    if (persons.length > 0) {
      const found = await directory.names(persons);
      setNames(new Map(found.map((f) => [f.id, f.display])));
    }
  }, [ops, account, directory]);

  useEffect(() => {
    void load();
  }, [load]);

  const shown = (row: AccountRight): string => (row.kind === "person" ? (names.get(row.subject) ?? row.subject) : row.subject);
  const rightName = (r: AccountRightKind): string => text(lang, `accountUse.right.${r}` as TextKey);
  // Answering for an account in releases is a person's (flow-api).
  const whoKind = right === "assign" ? "person" : kind;

  const grant = async (event: FormEvent) => {
    event.preventDefault();
    const who = subject.trim();
    if (who === "") {
      setNotice({ tone: "error", text: text(lang, "access.problem.who") });
      return;
    }
    setBusy(true);
    const done = await ops.grant(account, right, whoKind, who);
    setBusy(false);
    if (!done.ok) {
      setNotice({ tone: "error", text: refusal(lang, done) });
      return;
    }
    setNotice({ tone: "success", text: text(lang, "accountUse.granted", { right: rightName(right) }) });
    setSubject("");
    setRound((n) => n + 1);
    await load();
  };

  const revoke = async (row: AccountRight) => {
    setBusy(true);
    const done = await ops.revoke(row.id);
    setBusy(false);
    setAsking(null);
    setNotice(done.ok ? { tone: "success", text: text(lang, "accountUse.revoked", { name: shown(row), right: rightName(row.right) }) } : { tone: "error", text: refusal(lang, done) });
    if (done.ok) {
      await load();
    }
  };

  return (
    <Dialog labelledBy="account-use-title" onCancel={close}>
      <h2 id="account-use-title">{text(lang, "accountUse.title", { account })}</h2>
      <p>{text(lang, "accountUse.help")}</p>
      {rights === null && <p>{text(lang, "accountUse.loading")}</p>}
      {rights === "failed" && (
        <Alert tone="error">
          <Message>{text(lang, "accountUse.unreachable")}</Message>
        </Alert>
      )}
      {Array.isArray(rights) && rights.length === 0 && <p>{text(lang, "accountUse.none")}</p>}
      {Array.isArray(rights) && rights.length > 0 && (
        <div className={classes.tableScroll} tabIndex={0} aria-label={text(lang, "accountUse.list")}>
          <table className={classes.table}>
            <thead>
              <tr>
                <th scope="col">{text(lang, "access.who")}</th>
                <th scope="col">{text(lang, "access.kind")}</th>
                <th scope="col">{text(lang, "accountUse.right")}</th>
                <th scope="col">{text(lang, "access.action")}</th>
              </tr>
            </thead>
            <tbody>
              {rights.map((row) => (
                <tr key={row.id}>
                  <th scope="row">{shown(row)}</th>
                  <td>{text(lang, `access.kind.${row.kind}` as TextKey)}</td>
                  <td>{rightName(row.right)}</td>
                  <td>
                    {asking === row.id ? (
                      <>
                        <button type="button" className={classes.btn} data-pk-variant="danger" disabled={busy} onClick={() => void revoke(row)}>
                          {text(lang, "access.removeSure")}
                        </button>{" "}
                        <button type="button" className={classes.btn} data-pk-variant="ghost" onClick={() => setAsking(null)}>
                          {text(lang, "editor.cancel")}
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        className={classes.btn}
                        data-pk-variant="ghost"
                        aria-label={text(lang, "accountUse.revokeOf", { name: shown(row), right: rightName(row.right) })}
                        onClick={() => setAsking(row.id)}
                      >
                        {text(lang, "access.remove")}
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <form onSubmit={(e) => void grant(e)} noValidate>
        <h3>{text(lang, "accountUse.grantTitle")}</h3>
        <div className={classes.field}>
          <label htmlFor="account-use-right">{text(lang, "accountUse.right")}</label>
          <select
            id="account-use-right"
            aria-describedby="account-use-right-help"
            value={right}
            onChange={(e) => {
              setRight(e.target.value as AccountRightKind);
              setSubject("");
              setRound((n) => n + 1);
            }}
          >
            <option value="use">{rightName("use")}</option>
            <option value="assign">{rightName("assign")}</option>
          </select>
          <p id="account-use-right-help">{text(lang, `accountUse.rightHelp.${right}` as TextKey)}</p>
        </div>
        {right === "use" && (
          <div className={classes.field}>
            <label htmlFor="account-use-kind">{text(lang, "share.kind")}</label>
            <select
              id="account-use-kind"
              value={kind}
              onChange={(e) => {
                setKind(e.target.value as "person" | "group");
                setSubject("");
                setRound((n) => n + 1);
              }}
            >
              <option value="person">{text(lang, "share.person")}</option>
              <option value="group">{text(lang, "share.group")}</option>
            </select>
          </div>
        )}
        <div className={classes.field}>
          <label htmlFor="account-use-who">{text(lang, whoKind === "person" ? "share.person" : "share.group")}</label>
          <PrincipalInput key={round} id="account-use-who" lang={lang} kind={whoKind === "person" ? "persons" : "groups"} value={subject} onChange={setSubject} directory={directory} />
        </div>
        {notice !== null && (
          <Alert tone={notice.tone}>
            <Message>{notice.text}</Message>
          </Alert>
        )}
        <div className={classes.dialogActions}>
          <button type="submit" className={classes.btn} data-pk-variant="primary" disabled={busy}>
            {text(lang, "accountUse.grant")}
          </button>
          <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={close}>
            {text(lang, "share.close")}
          </button>
        </div>
      </form>
    </Dialog>
  );
}

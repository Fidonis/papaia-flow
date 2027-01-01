// Who has which role in a folder, and the way to give and take one
// (flow-api `/access/bindings`): the owner of a folder opens "Zugriff …" in
// the folder's menu, reads the roles given in this folder by name, adds a
// person or a group with a role in words and takes a role away again.
// flow-api checks every right again and refuses a change that would leave a
// folder without an owner.
import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { directoryWith, type Directory } from "./directoryApi";
import { FOLDER_ROLES, folderName, type Binding, type Designation, type Folder, type FolderRole, type Outcome } from "./folderApi";
import { text, type TextKey } from "./i18n";
import { Alert, Dialog, Message } from "./kit";
import { PrincipalInput } from "./PrincipalInput";

/** What the dialog reads and changes over flow-api (folderApi). */
export interface AccessOps {
  readonly list: (folder: string) => Promise<readonly Binding[] | null>;
  readonly add: (folder: string, kind: "person" | "group", subject: string, role: FolderRole) => Promise<Outcome>;
  readonly revoke: (id: number) => Promise<Outcome>;
  /** The persons named for the release of versions; absent: the dialog does not show them. */
  readonly named?: NamedOps | undefined;
}

export interface NamedOps {
  readonly list: (folder: string) => Promise<readonly Designation[] | null>;
  readonly add: (folder: string, person: string) => Promise<Outcome>;
  readonly revoke: (id: number) => Promise<Outcome>;
}

export interface AccessDialogProps {
  readonly lang: Language;
  readonly folder: Folder;
  readonly ops: AccessOps;
  readonly close: () => void;
  readonly directory?: Directory | undefined;
}

type Notice = { readonly tone: "success" | "warning" | "error"; readonly text: string };

function roleName(lang: Language, role: FolderRole): string {
  return text(lang, `access.role.${role}` as TextKey);
}

/** The rules of flow-api a person meets here, in words; any other refusal reads as flow-api worded it. */
const RULES: ReadonlySet<string> = new Set(["folder_without_owner", "shared_folder_needs_two_owners", "binding_exists", "binding_invalid", "designation_exists"]);

function refusal(lang: Language, outcome: Outcome): string {
  if (outcome.ok) {
    return "";
  }
  if (outcome.code === "FLOW-API-PERSON-UNKNOWN") {
    return text(lang, "access.rule.person_unknown");
  }
  if (outcome.detail !== undefined && RULES.has(outcome.detail)) {
    return text(lang, `access.rule.${outcome.detail}` as TextKey);
  }
  return outcome.text === "" ? text(lang, "unreachable.text") : outcome.text;
}

export function AccessDialog({ lang, folder, ops, close, directory: given }: AccessDialogProps): ReactElement {
  const directory = useRef(given ?? directoryWith()).current;
  // null: still reading; "failed": flow-api did not answer.
  const [bindings, setBindings] = useState<readonly Binding[] | "failed" | null>(null);
  const [names, setNames] = useState<ReadonlyMap<string, string>>(new Map());
  const [kind, setKind] = useState<"person" | "group">("person");
  const [subject, setSubject] = useState("");
  const [role, setRole] = useState<FolderRole>("runner");
  const [notice, setNotice] = useState<Notice | null>(null);
  const [busy, setBusy] = useState(false);
  // The role the person is asked about before it is taken away.
  const [asking, setAsking] = useState<number | null>(null);
  // A new field after each role given: the name shown starts empty again.
  const [round, setRound] = useState(0);

  const load = useCallback(async () => {
    const rows = await ops.list(folder.path);
    setBindings(rows ?? "failed");
    const persons = (rows ?? []).filter((b) => b.kind === "person").map((b) => b.subject);
    if (persons.length > 0) {
      const found = await directory.names(persons);
      setNames(new Map(found.map((f) => [f.id, f.display])));
    }
  }, [ops, folder.path, directory]);

  useEffect(() => {
    void load();
  }, [load]);

  const shown = (binding: Binding): string => (binding.kind === "person" ? (names.get(binding.subject) ?? binding.subject) : binding.subject);

  const add = async (event: FormEvent) => {
    event.preventDefault();
    const who = subject.trim();
    if (who === "") {
      setNotice({ tone: "error", text: text(lang, "access.problem.who") });
      return;
    }
    setBusy(true);
    const done = await ops.add(folder.path, kind, who, role);
    setBusy(false);
    if (!done.ok) {
      setNotice({ tone: "error", text: refusal(lang, done) });
      return;
    }
    const added = text(lang, "access.added", { role: roleName(lang, role) });
    setNotice(done.nobody === true ? { tone: "warning", text: `${added} ${text(lang, "access.nobody")}` } : { tone: "success", text: added });
    setSubject("");
    setRound((n) => n + 1);
    await load();
  };

  const revoke = async (binding: Binding) => {
    setBusy(true);
    const done = await ops.revoke(binding.id);
    setBusy(false);
    setAsking(null);
    setNotice(
      done.ok
        ? { tone: "success", text: text(lang, "access.removed", { name: shown(binding), role: roleName(lang, binding.role) }) }
        : { tone: "error", text: refusal(lang, done) },
    );
    if (done.ok) {
      await load();
    }
  };

  return (
    <Dialog labelledBy="folder-access-title" onCancel={close}>
      <h2 id="folder-access-title">{text(lang, "access.title", { name: folderName(folder) })}</h2>
      <p>{text(lang, "access.help")}</p>
      {bindings === null && <p>{text(lang, "access.loading")}</p>}
      {bindings === "failed" && (
        <Alert tone="error">
          <Message>{text(lang, "access.unreachable")}</Message>
        </Alert>
      )}
      {Array.isArray(bindings) && bindings.length === 0 && <p>{text(lang, "access.none")}</p>}
      {Array.isArray(bindings) && bindings.length > 0 && (
        <div className={classes.tableScroll} tabIndex={0} aria-label={text(lang, "access.list")}>
          <table className={classes.table}>
            <thead>
              <tr>
                <th scope="col">{text(lang, "access.who")}</th>
                <th scope="col">{text(lang, "access.kind")}</th>
                <th scope="col">{text(lang, "access.role")}</th>
                <th scope="col">{text(lang, "access.action")}</th>
              </tr>
            </thead>
            <tbody>
              {bindings.map((binding) => (
                <tr key={binding.id}>
                  <th scope="row">{shown(binding)}</th>
                  <td>{text(lang, `access.kind.${binding.kind}` as TextKey)}</td>
                  <td>{roleName(lang, binding.role)}</td>
                  <td>
                    {asking === binding.id ? (
                      <>
                        <button type="button" className={classes.btn} data-pk-variant="danger" disabled={busy} onClick={() => void revoke(binding)}>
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
                        aria-label={text(lang, "access.removeOf", { name: shown(binding), role: roleName(lang, binding.role) })}
                        onClick={() => setAsking(binding.id)}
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
      {ops.named !== undefined && <Named lang={lang} folder={folder} ops={ops.named} directory={directory} />}
      <form onSubmit={(e) => void add(e)} noValidate>
        <h3>{text(lang, "access.addTitle")}</h3>
        <div className={classes.field}>
          <label htmlFor="folder-access-kind">{text(lang, "share.kind")}</label>
          <select
            id="folder-access-kind"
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
        <div className={classes.field}>
          <label htmlFor="folder-access-who">{text(lang, kind === "person" ? "share.person" : "share.group")}</label>
          <PrincipalInput
            key={round}
            id="folder-access-who"
            lang={lang}
            kind={kind === "person" ? "persons" : "groups"}
            value={subject}
            onChange={setSubject}
            directory={directory}
          />
        </div>
        <div className={classes.field}>
          <label htmlFor="folder-access-role">{text(lang, "access.role")}</label>
          <select id="folder-access-role" aria-describedby="folder-access-role-help" value={role} onChange={(e) => setRole(e.target.value as FolderRole)}>
            {FOLDER_ROLES.map((r) => (
              <option key={r} value={r}>
                {roleName(lang, r)}
              </option>
            ))}
          </select>
          <p id="folder-access-role-help">{text(lang, `access.roleHelp.${role}` as TextKey)}</p>
        </div>
        {notice !== null && (
          <Alert tone={notice.tone}>
            <Message>{notice.text}</Message>
          </Alert>
        )}
        <div className={classes.dialogActions}>
          <button type="submit" className={classes.btn} data-pk-variant="primary" disabled={busy}>
            {text(lang, "access.add")}
          </button>
          <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={close}>
            {text(lang, "share.close")}
          </button>
        </div>
      </form>
    </Dialog>
  );
}

/** Who answers for the data of the folder when a version is released (ADR 0048): named here or on a folder above. */
function Named({ lang, folder, ops, directory }: { readonly lang: Language; readonly folder: Folder; readonly ops: NamedOps; readonly directory: Directory }): ReactElement {
  const [rows, setRows] = useState<readonly Designation[] | "failed" | null>(null);
  const [names, setNames] = useState<ReadonlyMap<string, string>>(new Map());
  const [person, setPerson] = useState("");
  const [notice, setNotice] = useState<Notice | null>(null);
  const [busy, setBusy] = useState(false);
  const [asking, setAsking] = useState<number | null>(null);
  const [round, setRound] = useState(0);

  const load = useCallback(async () => {
    const found = await ops.list(folder.path);
    setRows(found ?? "failed");
    if (found !== null && found.length > 0) {
      const known = await directory.names(found.map((d) => d.person));
      setNames(new Map(known.map((f) => [f.id, f.display])));
    }
  }, [ops, folder.path, directory]);

  useEffect(() => {
    void load();
  }, [load]);

  const shown = (d: Designation): string => names.get(d.person) ?? d.person;

  const add = async () => {
    const who = person.trim();
    if (who === "") {
      setNotice({ tone: "error", text: text(lang, "access.named.problem") });
      return;
    }
    setBusy(true);
    const done = await ops.add(folder.path, who);
    setBusy(false);
    setNotice(done.ok ? { tone: "success", text: text(lang, "access.named.added") } : { tone: "error", text: refusal(lang, done) });
    if (done.ok) {
      setPerson("");
      setRound((n) => n + 1);
      await load();
    }
  };

  const revoke = async (d: Designation) => {
    setBusy(true);
    const done = await ops.revoke(d.id);
    setBusy(false);
    setAsking(null);
    setNotice(done.ok ? { tone: "success", text: text(lang, "access.named.removed", { name: shown(d) }) } : { tone: "error", text: refusal(lang, done) });
    if (done.ok) {
      await load();
    }
  };

  return (
    <section aria-labelledby="folder-named-title">
      <h3 id="folder-named-title">{text(lang, "access.named.title")}</h3>
      <p>{text(lang, "access.named.help")}</p>
      {rows === "failed" && (
        <Alert tone="error">
          <Message>{text(lang, "access.named.unreachable")}</Message>
        </Alert>
      )}
      {Array.isArray(rows) && !rows.some((d) => d.kind === "data_owner") && <p>{text(lang, "access.named.none")}</p>}
      {Array.isArray(rows) && rows.length > 0 && (
        <ul>
          {rows.map((d) => (
            <li key={d.id}>
              {text(lang, `access.named.kind.${d.kind}` as TextKey)}: {shown(d)}
              {d.folder !== folder.path ? (
                <> ({text(lang, d.folder === "/" ? "access.named.fromAll" : "access.named.from", { folder: d.folder })})</>
              ) : asking === d.id ? (
                <>
                  {" "}
                  <button type="button" className={classes.btn} data-pk-variant="danger" disabled={busy} onClick={() => void revoke(d)}>
                    {text(lang, "access.removeSure")}
                  </button>{" "}
                  <button type="button" className={classes.btn} data-pk-variant="ghost" onClick={() => setAsking(null)}>
                    {text(lang, "editor.cancel")}
                  </button>
                </>
              ) : (
                <>
                  {" "}
                  <button type="button" className={classes.btn} data-pk-variant="ghost" aria-label={text(lang, "access.named.removeOf", { name: shown(d) })} onClick={() => setAsking(d.id)}>
                    {text(lang, "access.remove")}
                  </button>
                </>
              )}
            </li>
          ))}
        </ul>
      )}
      <div className={classes.field}>
        <label htmlFor="folder-named-who">{text(lang, "access.named.who")}</label>
        <PrincipalInput key={round} id="folder-named-who" lang={lang} kind="persons" value={person} onChange={setPerson} directory={directory} />
      </div>
      {notice !== null && (
        <Alert tone={notice.tone}>
          <Message>{notice.text}</Message>
        </Alert>
      )}
      <p>
        <button type="button" className={classes.btn} data-pk-variant="secondary" disabled={busy} onClick={() => void add()}>
          {text(lang, "access.named.add")}
        </button>
      </p>
    </section>
  );
}

// The page "Not-Aus" (FLO-55, ADR 0225): what is halted right now, since when,
// by whom and why, with a button per switch to lift it; and the form to halt
// all of Flow, one folder with everything below it, or one workflow. Folders
// and workflows are chosen from the lists flow-api gives, never typed; a
// person's own folder names the person, so the workflows of one person are
// halted with their folder. Before the switch is set the page says which
// workflows it reaches. flow-api decides every right again.
import { useCallback, useEffect, useState, type FormEvent, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { halt, setSwitch, type Halt, type Outcome, type SwitchDetail } from "./adminApi";
import type { Fetch } from "./api";
import { Refused } from "./Admin";
import { Confirm } from "./Confirm";
import { folderName, readFolders, type Folder } from "./folderApi";
import { text } from "./i18n";
import { Alert, Badge, Empty, List, ListRow, Message, Section } from "./kit";
import { formatWhen } from "./labels";
import { readLibrary, type Item } from "./libraryApi";
import type { Loaded } from "./startApi";

const REASON_MAX = 500;
const NAMED_MAX = 5;

type Kind = "global" | "folder" | "workflow";

interface Asking {
  readonly scope: string;
  readonly on: boolean;
}

/** "folder:sales/eu" and "folder:/sales/eu" are both the folder "/sales/eu". */
export function scopeFolder(scope: string): string | null {
  if (!scope.startsWith("folder:")) {
    return null;
  }
  const path = scope.slice("folder:".length);
  return path.startsWith("/") ? path : "/" + path;
}

function within(path: string, folder: string): boolean {
  return path === folder || path.startsWith(folder + "/");
}

/** The workflows a scope reaches, of those the page knows. */
export function reached(scope: string, workflows: readonly Item[]): readonly Item[] {
  if (scope === "global" || scope === "platform") {
    return workflows;
  }
  const folder = scopeFolder(scope);
  if (folder !== null) {
    return workflows.filter((w) => within(w.folder.startsWith("/") ? w.folder : "/" + w.folder, folder));
  }
  if (scope.startsWith("workflow:")) {
    const name = scope.slice("workflow:".length);
    return workflows.filter((w) => w.workflow === name);
  }
  return [];
}

function folderLabel(lang: Language, folder: Folder): string {
  const name = folderName(folder);
  if (folder.holder !== undefined) {
    return text(lang, "halt.folderOf", { name, person: folder.holder.name || folder.holder.id, path: folder.path });
  }
  return text(lang, "halt.folderPath", { name, path: folder.path });
}

/** A scope in words, with the names of folders and workflows the page knows. */
export function scopeLabel(lang: Language, scope: string, folders: readonly Folder[], workflows: readonly Item[]): string {
  if (scope === "global") {
    return text(lang, "admin.halt.scopeGlobal");
  }
  if (scope === "platform") {
    return text(lang, "admin.halt.scopePlatform");
  }
  const folder = scopeFolder(scope);
  if (folder !== null) {
    const known = folders.find((f) => f.path === folder);
    return text(lang, "halt.scope.folder", { name: known === undefined ? folder : folderLabel(lang, known) });
  }
  const at = scope.indexOf(":");
  const kind = scope.slice(0, at);
  const name = scope.slice(at + 1);
  if (kind === "workflow") {
    const known = workflows.find((w) => w.workflow === name);
    return text(lang, "halt.scope.workflow", { name: known === undefined ? name : known.title || name });
  }
  return text(lang, "admin.halt.scopeProvider", { name });
}

function Reach({ lang, items, scope }: { readonly lang: Language; readonly items: readonly Item[]; readonly scope: string }): ReactElement {
  if (scope === "global") {
    return <p>{text(lang, "halt.reach.global", { count: String(items.length) })}</p>;
  }
  if (items.length === 0) {
    return <p>{text(lang, "halt.reach.none")}</p>;
  }
  const active = items.filter((w) => w.status === "active").length;
  const named = items.slice(0, NAMED_MAX).map((w) => w.title || w.workflow);
  const rest = items.length - named.length;
  return (
    <p>
      {text(lang, "halt.reach.some", { count: String(items.length), active: String(active) })} {named.join(", ")}
      {rest > 0 ? " " + text(lang, "halt.reach.more", { count: String(rest) }) : ""}
    </p>
  );
}

function Concept({ lang }: { readonly lang: Language }): ReactElement {
  return (
    <details className="flow-halt-concept">
      <summary>{text(lang, "halt.concept.title")}</summary>
      <ul>
        <li>{text(lang, "halt.concept.tree")}</li>
        <li>{text(lang, "halt.concept.roles")}</li>
        <li>{text(lang, "halt.concept.own")}</li>
        <li>{text(lang, "halt.concept.share")}</li>
        <li>{text(lang, "halt.concept.admin")}</li>
      </ul>
    </details>
  );
}

function since(lang: Language, detail: SwitchDetail | undefined): string {
  if (detail === undefined) {
    return "";
  }
  const parts = [
    detail.at === "" ? "" : text(lang, "halt.since", { when: formatWhen(lang, detail.at) }),
    detail.by,
    detail.reason === "" ? "" : text(lang, "halt.because", { reason: detail.reason }),
  ];
  return parts.filter((p) => p !== "").join(" · ");
}

export interface EmergencyStopProps {
  readonly lang: Language;
  readonly csrf: string;
  readonly fetcher?: Fetch | undefined;
}

export function EmergencyStopPage({ lang, csrf, fetcher }: EmergencyStopProps): ReactElement {
  const [state, setState] = useState<Loaded<Halt> | null>(null);
  const [folders, setFolders] = useState<readonly Folder[]>([]);
  const [workflows, setWorkflows] = useState<readonly Item[]>([]);
  const [kind, setKind] = useState<Kind>("folder");
  const [folder, setFolder] = useState("");
  const [workflow, setWorkflow] = useState("");
  const [reason, setReason] = useState("");
  const [asking, setAsking] = useState<Asking | null>(null);
  const [clearReason, setClearReason] = useState("");
  const [problem, setProblem] = useState("");
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [busy, setBusy] = useState(false);

  const reload = useCallback(() => {
    void halt(lang, fetcher).then(setState);
  }, [lang, fetcher]);
  useEffect(() => {
    reload();
    const get = fetcher as ((input: string, init?: RequestInit) => Promise<Response>) | undefined;
    void readFolders("view", get).then((list) => setFolders(list?.folders ?? []));
    void readLibrary({ q: "", status: "", trigger: "", folder: "" }, get).then((list) => setWorkflows(list?.workflows ?? []));
  }, [reload, fetcher]);

  if (state === null || state.kind !== "ok") {
    return <Refused lang={lang} state={state} />;
  }
  const on = state.value.switches;
  const details = new Map(state.value.details.map((d) => [d.scope, d]));
  const shared = folders.filter((f) => !f.private);
  const own = folders.filter((f) => f.private);
  const target = kind === "global" ? "global" : kind === "folder" ? (folder === "" ? "" : `folder:${folder}`) : workflow === "" ? "" : `workflow:${workflow}`;
  const byFolder = new Map<string, Item[]>();
  for (const w of [...workflows].sort((a, b) => (a.title || a.workflow).localeCompare(b.title || b.workflow, lang))) {
    byFolder.set(w.folder, [...(byFolder.get(w.folder) ?? []), w]);
  }
  const folderTitle = (path: string): string => {
    const p = path.startsWith("/") ? path : "/" + path;
    const known = folders.find((f) => f.path === p);
    return known === undefined ? p : folderLabel(lang, known);
  };

  const ask = (e: FormEvent) => {
    e.preventDefault();
    setOutcome(null);
    if (target === "") {
      setProblem(text(lang, kind === "folder" ? "halt.chooseFolder" : "halt.chooseWorkflow"));
      return;
    }
    if (reason.trim() === "" || reason.length > REASON_MAX) {
      // flow-control keeps the reason of every switch (AR-48).
      setProblem(text(lang, "admin.halt.reasonRequired"));
      return;
    }
    setProblem("");
    setAsking({ scope: target, on: true });
  };
  const confirm = () => {
    if (asking === null) {
      return;
    }
    const why = (asking.on ? reason : clearReason).trim();
    if (why === "" || why.length > REASON_MAX) {
      setProblem(text(lang, "admin.halt.reasonRequired"));
      return;
    }
    setBusy(true);
    void setSwitch(asking.scope, asking.on, why, csrf, crypto.randomUUID(), lang, fetcher).then((done) => {
      setBusy(false);
      setAsking(null);
      setProblem("");
      setOutcome(done);
      if (done.ok) {
        setReason("");
        setClearReason("");
        reload();
      }
    });
  };
  const askingLabel = asking === null ? "" : scopeLabel(lang, asking.scope, folders, workflows);

  return (
    <div className="flow-halt">
      {state.value.stopped && (
        <Alert tone="error">
          <Message>{state.value.notice}</Message>
        </Alert>
      )}
      <Section title={text(lang, "halt.now")} id="halt-active" count={on.length}>
        {on.length === 0 ? (
          <Empty text={text(lang, "admin.halt.none")} symbol="circle-check" />
        ) : (
          <List label={text(lang, "halt.now")}>
            {on.map((s) => (
              <ListRow
                key={s}
                symbol="warning"
                primary={scopeLabel(lang, s, folders, workflows)}
                meta={since(lang, details.get(s))}
                trail={
                  <button
                    type="button"
                    className={classes.btn}
                    data-pk-variant="secondary"
                    aria-label={text(lang, "halt.liftOne", { scope: scopeLabel(lang, s, folders, workflows) })}
                    onClick={() => {
                      setOutcome(null);
                      setProblem("");
                      setAsking({ scope: s, on: false });
                    }}
                  >
                    {text(lang, "halt.lift")}
                  </button>
                }
              />
            ))}
          </List>
        )}
      </Section>
      <Section title={text(lang, "admin.halt.set")} id="halt-set" lang={lang} about={text(lang, "admin.halt.description")}>
        <form onSubmit={ask} noValidate className="flow-halt-form">
          <fieldset className="flow-halt-kind">
            <legend>{text(lang, "halt.what")}</legend>
            <div className="flow-halt-kinds">
              {(["folder", "workflow", "global"] as const).map((k) => (
                <label key={k}>
                  <input type="radio" name="halt-kind" value={k} checked={kind === k} onChange={() => setKind(k)} />
                  {text(lang, `halt.kind.${k}`)}
                </label>
              ))}
            </div>
          </fieldset>
          {kind === "folder" && (
            <div className={classes.field}>
              <label htmlFor="h-folder">{text(lang, "admin.halt.folder")}</label>
              <select id="h-folder" value={folder} onChange={(e) => setFolder(e.target.value)}>
                <option value="">{text(lang, "halt.chooseFolderOption")}</option>
                {shared.length > 0 && (
                  <optgroup label={text(lang, "halt.sharedFolders")}>
                    {shared.map((f) => (
                      <option key={f.path} value={f.path}>
                        {" ".repeat(Math.max(0, f.depth - 1)) + folderLabel(lang, f)}
                      </option>
                    ))}
                  </optgroup>
                )}
                {own.length > 0 && (
                  <optgroup label={text(lang, "halt.ownFolders")}>
                    {own.map((f) => (
                      <option key={f.path} value={f.path}>
                        {folderLabel(lang, f)}
                      </option>
                    ))}
                  </optgroup>
                )}
              </select>
            </div>
          )}
          {kind === "workflow" && (
            <div className={classes.field}>
              <label htmlFor="h-workflow">{text(lang, "admin.halt.workflow")}</label>
              <select id="h-workflow" value={workflow} onChange={(e) => setWorkflow(e.target.value)}>
                <option value="">{text(lang, "halt.chooseWorkflowOption")}</option>
                {[...byFolder.entries()].map(([path, items]) => (
                  <optgroup key={path} label={folderTitle(path)}>
                    {items.map((w) => (
                      <option key={w.workflow} value={w.workflow}>
                        {w.title || w.workflow}
                      </option>
                    ))}
                  </optgroup>
                ))}
              </select>
            </div>
          )}
          {target !== "" && (
            <div className="flow-halt-reach" role="status">
              <Badge text={text(lang, "halt.reach.title")} tone="warning" />
              <Reach lang={lang} items={reached(target, workflows)} scope={target} />
            </div>
          )}
          <div className={classes.field}>
            <label htmlFor="h-reason">{text(lang, "admin.halt.reason")}</label>
            <input id="h-reason" maxLength={REASON_MAX} value={reason} onChange={(e) => setReason(e.target.value)} />
          </div>
          {problem !== "" && asking === null && (
            <p className={classes.fieldError} role="alert">
              {problem}
            </p>
          )}
          <div className={classes.formActions}>
            <button type="submit" className={classes.btn} data-pk-variant="danger">
              {text(lang, "admin.halt.setButton")}
            </button>
          </div>
        </form>
        <Concept lang={lang} />
      </Section>
      {outcome !== null && (
        <Alert tone={outcome.ok ? "success" : "error"}>
          <Message>{outcome.ok ? text(lang, "admin.saved") : outcome.forbidden ? text(lang, "admin.noAccessText") : outcome.problem || text(lang, "admin.failed")}</Message>
        </Alert>
      )}
      {asking !== null && (
        <Confirm
          lang={lang}
          action={asking.on ? "halt.set" : "halt.clear"}
          title={text(lang, asking.on ? "admin.halt.confirmSet" : "admin.halt.confirmClear", { scope: askingLabel })}
          confirm={text(lang, asking.on ? "admin.halt.setButton" : "admin.halt.clearButton")}
          busy={busy}
          onConfirm={confirm}
          onCancel={() => {
            setAsking(null);
            setProblem("");
          }}
        >
          <p>{text(lang, asking.on ? "admin.halt.confirmSetText" : "admin.halt.confirmClearText")}</p>
          {!asking.on && (
            <div className={classes.field}>
              <label htmlFor="h-clear-reason">{text(lang, "admin.halt.reason")}</label>
              <input id="h-clear-reason" maxLength={REASON_MAX} value={clearReason} onChange={(e) => setClearReason(e.target.value)} />
            </div>
          )}
          {problem !== "" && (
            <p className={classes.fieldError} role="alert">
              {problem}
            </p>
          )}
        </Confirm>
      )}
    </div>
  );
}

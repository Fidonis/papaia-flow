// The pages of the editor (oberflaeche 6.1, routes /workflows/new and
// /workflows/{id}/edit; FL-04 no. 9 and 14; ADR 0166). The editor saves the
// draft one second after the last change under the revision it read; a save
// of someone else in between is a conflict that keeps the change in this
// window. Opening a workflow takes its edit lock and leaving the page ends it;
// while another person holds it the editor only shows the workflow. The
// palette offers what the catalogue lists for this person and counts the
// rest; flow-api refuses a draft with a block the person may not use.

import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { TRIAL_POLL_MS } from "./trialPoll";
import { text, type TextKey } from "./i18n";
import { validationMessage } from "./i18n/validation";
import { Alert, Badge, ErrorBlock, Help, HelpLabel, Loading, Message } from "./kit";
import { Editor } from "./editor/Editor";
import { choicesOf, type Hidden } from "./editor/catalog";
import { fieldsOf, type Problem } from "./editor/form";
import { forStorage, type BlockChoice, type Definition } from "./editor/structure";
import type { UsableConnection } from "./adminApi";
import { draftApi, FOLDER, NAME, type DraftApi, type Saved, type ScratchMark } from "./draftApi";
import { FolderPicker } from "./FolderPicker";
import { createFolder, renameFolder, rememberFolder, toMetadata, toPath, type FolderList, type Outcome } from "./folderApi";
import { NewFolderDialog } from "./FolderManagement";
import { slug } from "./Start";
import { IconPicker } from "./IconPicker";
import { DEFAULT_ICON, type WorkflowIcon } from "./workflowIcons";
import { usableAccounts } from "./startApi";
import { EditorSubmit } from "./EditorSubmit";
import { submitApi, type SubmitApi } from "./submitApi";
import { evaluateWith } from "./editor/livePreview";
import { isReal } from "./trialHandoff";
import { TestLauncher, type LaunchRequest } from "./editor/TestLauncher";
import type { TrialShown } from "./editor/TrialPanel";
import { hasStep, stepOfAddress } from "./editor/openStep";
import { testRunResult, type TrialOutcome } from "./releaseApi";

// One client for every page; it calls fetch only when a request is made.
const DRAFTS = draftApi();
const REVIEW = submitApi();

/** Seconds of quiet after a change before it is saved (FL-04 no. 14). */
export const SAVE_DELAY_MS = 1000;
/** The lock lasts 120 s on the server; the open editor renews it well before. */
export const RENEW_MS = 30000;

type Status =
  | { readonly kind: "idle" }
  | { readonly kind: "saving" }
  | { readonly kind: "saved"; readonly at: string }
  | { readonly kind: "incomplete"; readonly codes: readonly string[]; readonly path?: string; readonly kept?: boolean }
  | { readonly kind: "conflict"; readonly by: string }
  | { readonly kind: "refused"; readonly problem: string };

export interface EditorPageProps {
  readonly lang: Language;
  readonly csrf: string;
  /** The person manages connections (flow-admin): a step without one links to them. */
  readonly admin?: boolean;
  readonly api?: DraftApi;
  /** Submission for review (FL-06); flow-api decides. */
  readonly review?: SubmitApi;
  /**
   * Replaces the address once a new workflow is stored, without a reload,
   * and the page's title "Neuer Ablauf" by "Ablauf bearbeiten" ([from, to]).
   */
  readonly rename?: (address: string, title: readonly [string, string]) => void;
  /** Reloads the page (after a conflict). */
  readonly reload?: () => void;
}

interface Palette {
  readonly blocks: readonly BlockChoice[];
  readonly hidden: readonly Hidden[];
}

function editAddress(workflow: string): string {
  return `/workflows/${workflow}/edit`;
}

function usePalette(api: DraftApi, lang: Language): Palette | null | undefined {
  const [palette, setPalette] = useState<Palette | null | undefined>(undefined);
  useEffect(() => {
    let live = true;
    void api.catalogue(lang).then((entries) => {
      if (live) {
        setPalette(entries === null ? null : choicesOf(entries, lang));
      }
    });
    return () => {
      live = false;
    };
  }, [api, lang]);
  return palette;
}

function Unreachable({ lang }: { readonly lang: Language }): ReactElement {
  return (
    <Alert tone="error">
      <Message>{text(lang, "unreachable.text")}</Message>
    </Alert>
  );
}

/** /workflows/new: title, short name and folder, then the editor on an empty draft. */
export function NewWorkflowPage({
  lang,
  csrf,
  admin = false,
  api = DRAFTS,
  review = REVIEW,
  rename = replaceAddress,
  reload = reloadPage,
  accountsOf = usableAccounts,
  folders,
  folderQuery = folderOfAddress(),
  newFolder = makeFolder,
}: EditorPageProps & {
  readonly accountsOf?: () => Promise<string[]>;
  /** The folders to choose from (`GET /folders?for=create`). */
  readonly folders?: () => Promise<FolderList | null>;
  /** `?folder=` of the address: the folder the library showed. */
  readonly folderQuery?: string | null;
  /** Creating a folder right from the page: the folder, then its display name. */
  readonly newFolder?: (path: string, title: string, csrf: string) => Promise<Outcome>;
}): ReactElement {
  const palette = usePalette(api, lang);
  const [creatingBelow, setCreatingBelow] = useState<string | null>(null);
  const [folderVersion, setFolderVersion] = useState(0);
  const [place, setPlace] = useState<{ title: string; name: string; folder: string; account: string; icon: WorkflowIcon }>({ title: "", name: "", folder: "", account: "", icon: DEFAULT_ICON });
  // A workflow that starts by itself or waits for a decision runs under a
  // service account (FLO-05-A2); flow-api checks the right to name it.
  const [accounts, setAccounts] = useState<readonly string[]>([]);
  useEffect(() => {
    void accountsOf().then(setAccounts);
  }, [accountsOf]);
  const [problem, setProblem] = useState<TextKey | null>(null);
  const [draft, setDraft] = useState<Definition | null>(null);

  if (palette === undefined) {
    return <Loading lang={lang} />;
  }
  if (palette === null) {
    return <Unreachable lang={lang} />;
  }
  if (draft !== null) {
    const name = String((draft.metadata as Record<string, unknown>).name);
    return (
      <DraftEditor
        lang={lang}
        csrf={csrf}
        admin={admin}
        api={api}
        review={review}
        workflow={name}
        initial={draft}
        revision=""
        holder={null}
        palette={palette}
        rename={rename}
        reload={reload}
      />
    );
  }
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const title = place.title.trim();
    const found: TextKey | null =
      title === ""
        ? "start.problem.titleEmpty"
        : title.length > 120 || title.includes("${")
        ? "start.problem.title"
        : !NAME.test(place.name)
          ? "start.problem.name"
          : !FOLDER.test(place.folder)
            ? "start.problem.folder"
            : null;
    setProblem(found);
    // The field the finding is about takes the focus; its message stands below it.
    const at = found === "start.problem.titleEmpty" || found === "start.problem.title" ? "new-title" : found === "start.problem.name" ? "new-name" : null;
    if (at !== null) {
      setTimeout(() => document.getElementById(at)?.focus(), 0);
    }
    if (found === null) {
      rememberFolder(toPath(place.folder));
      setDraft({
        apiVersion: "flow.papaia/v1beta1",
        kind: "Workflow",
        metadata: { name: place.name, folder: place.folder, title, ...(place.icon === DEFAULT_ICON ? {} : { icon: place.icon }) },
        spec: {
          data_class: "internal",
          run_as: place.account === "" ? { mode: "caller" } : { mode: "service", identity: place.account },
          triggers: [],
          steps: [],
        },
      });
    }
  };
  const pickFolder = (path: string) => setPlace((now) => ({ ...now, folder: toMetadata(path) }));
  const field = (id: string, label: TextKey, value: string, max: number, change: (v: string) => void, help?: TextKey, error: TextKey | null = null) => (
    <div className={classes.field}>
      {help !== undefined ? (
        <HelpLabel lang={lang} htmlFor={id} label={text(lang, label)} help={<p>{text(lang, help)}</p>} />
      ) : (
        <label htmlFor={id}>{text(lang, label)}</label>
      )}
      <input
        id={id}
        required
        maxLength={max}
        value={value}
        aria-invalid={error !== null ? true : undefined}
        aria-describedby={[help !== undefined ? `${id}-help` : "", error !== null ? `${id}-error` : ""].filter((x) => x !== "").join(" ") || undefined}
        onChange={(e) => change(e.target.value)}
      />
      {error !== null && (
        <p id={`${id}-error`} className={classes.fieldError}>
          {text(lang, error)}
        </p>
      )}
    </div>
  );
  const titleError = problem === "start.problem.titleEmpty" || problem === "start.problem.title" ? problem : null;
  const own = place.account === "";
  return (
    <div className="flow-new">
      <form className={`${classes.stack} flow-new-form`} onSubmit={submit} noValidate>
        {field("new-title", "start.titleField", place.title, 120, (title) => setPlace({ ...place, title, name: slug(title) }), undefined, titleError)}
        <FolderPicker
          // A new key loads the list again with the new folder in it.
          key={folderVersion}
          lang={lang}
          id="new-folder"
          value={toPath(place.folder)}
          onChange={pickFolder}
          query={folderQuery}
          load={folders}
          newFolder={setCreatingBelow}
        />
        <IconPicker lang={lang} name="new-icon" folded value={place.icon} onChange={(icon) => setPlace({ ...place, icon })} />
        <fieldset className="flow-new-runas" aria-describedby={accounts.length === 0 || !own ? "new-runas-help" : undefined}>
          <legend>{text(lang, "new.runAs")}</legend>
          <Help lang={lang} id="new-runas-about" about={text(lang, "new.runAs")}>
            <p>
              <strong>{text(lang, "new.runAsMe")}:</strong> {text(lang, "new.runAsMeHelp")}
            </p>
            <p>
              <strong>{text(lang, "new.runAsAccount")}:</strong> {text(lang, "new.runAsAccountHelp")}
            </p>
          </Help>
          <label className="flow-new-option">
            <input type="radio" name="new-runas" checked={own} onChange={() => setPlace({ ...place, account: "" })} />
            <span>{text(lang, "new.runAsMe")}</span>
          </label>
          <label className="flow-new-option" data-disabled={accounts.length === 0 ? "true" : undefined}>
            <input
              type="radio"
              name="new-runas"
              checked={!own}
              disabled={accounts.length === 0}
              onChange={() => setPlace({ ...place, account: accounts[0] ?? "" })}
            />
            <span>{text(lang, "new.runAsAccount")}</span>
          </label>
          {!own && accounts.length > 1 && (
            <div className={classes.field}>
              <label htmlFor="new-account">{text(lang, "start.account")}</label>
              <select id="new-account" value={place.account} onChange={(e) => setPlace({ ...place, account: e.target.value })}>
                {accounts.map((a) => (
                  <option key={a} value={a}>
                    {a}
                  </option>
                ))}
              </select>
            </div>
          )}
          {!own && accounts.length === 1 && <p>{text(lang, "new.theAccount", { account: place.account })}</p>}
          {accounts.length === 0 ? (
            <p id="new-runas-help" className="flow-new-note">
              {text(lang, "new.noAccount")}
            </p>
          ) : (
            !own && (
              <p id="new-runas-help" className="flow-new-note">
                {text(lang, "new.accountWho")}
              </p>
            )
          )}
        </fieldset>
        <details className="flow-new-advanced" open={problem === "start.problem.name" ? true : undefined}>
          <summary>{text(lang, "new.advanced")}</summary>
          {field("new-name", "start.nameField", place.name, 63, (name) => setPlace({ ...place, name }), "new.nameHelp", problem === "start.problem.name" ? problem : null)}
        </details>
        {problem === "start.problem.folder" && (
          <Alert tone="error">
            <Message>{text(lang, problem)}</Message>
          </Alert>
        )}
        <div className={classes.formActions}>
          <button type="submit" className={classes.btn} data-pk-variant="primary">
            {text(lang, "draft.create")}
          </button>
          <a className={classes.btn} data-pk-variant="secondary" href="/workflows">
            {text(lang, "editor.back")}
          </a>
        </div>
      </form>
      <aside className={`${classes.card} flow-new-next`} aria-labelledby="new-next-title">
        <div className="flow-help-head">
          <h2 id="new-next-title">{text(lang, "new.nextTitle")}</h2>
          <Help lang={lang} id="new-next-about" about={text(lang, "new.nextTitle")}>
            <p>{text(lang, "draft.newLead")}</p>
            <ol>
              <li>{text(lang, "new.next1")}</li>
              <li>{text(lang, "new.next2")}</li>
              <li>{text(lang, "new.next3")}</li>
              <li>{text(lang, "new.next4")}</li>
            </ol>
            <p>{text(lang, "new.fromTemplate")}</p>
          </Help>
        </div>
        <a className={classes.btn} data-pk-variant="secondary" href="/templates">
          {text(lang, "new.toTemplates")}
        </a>
      </aside>
      {creatingBelow !== null && (
        <NewFolderDialog
          lang={lang}
          parent={creatingBelow}
          create={(path, title) => newFolder(path, title, csrf)}
          close={(made) => {
            setCreatingBelow(null);
            if (made !== null) {
              pickFolder(made);
              setFolderVersion((v) => v + 1);
            }
          }}
        />
      )}
    </div>
  );
}

/** A folder made from the page "Neuer Ablauf", named in a second call: the
 *  folder stands even when its name could not be set (as in the library). */
async function makeFolder(path: string, title: string, csrf: string): Promise<Outcome> {
  const made = await createFolder(path, csrf);
  if (made.ok && title.trim() !== "") {
    await renameFolder(path, title, csrf);
  }
  return made;
}

/** /workflows/{id}/edit: the newest stored version, with the edit lock. */
export function EditWorkflowPage({
  lang,
  csrf,
  admin = false,
  workflow,
  api = DRAFTS,
  review = REVIEW,
  rename = replaceAddress,
  reload = reloadPage,
  trial: given,
  trialResult = testRunResult,
}: EditorPageProps & {
  readonly workflow: string;
  /** The id of a test run's result after the silent sign-in (`?trial=`). */
  readonly trial?: string | null;
  readonly trialResult?: (id: string) => Promise<TrialOutcome | null>;
}): ReactElement {
  // `?step=` of the run view first: it takes out only its own parameter, `?trial=` the whole query.
  const [step] = useState(stepOfAddress);
  // Read once: the address loses the parameter at once (a reload shows no stale result).
  const [trial] = useState(() => (given === undefined ? trialOfAddress() : given));
  const palette = usePalette(api, lang);
  const [opened, setOpened] = useState<{ document: Definition; revision: string; holder: string | null; live?: boolean } | "missing" | null | undefined>(
    undefined,
  );
  // The person's scratch copy of a draft that was not valid yet (ADR 0215), offered once.
  const [offer, setOffer] = useState<ScratchMark | null>(null);
  // Bumped when the scratch copy is opened: the editor starts again from it.
  const [generation, setGeneration] = useState(0);
  useEffect(() => {
    let live = true;
    void (async () => {
      const draft = await api.read(workflow);
      if (draft === "missing") {
        // No draft yet: a new workflow that was never valid may have a scratch copy only.
        const only = (await api.scratch?.(workflow)) ?? null;
        if (live) {
          setOpened(only === null ? "missing" : { document: only.document, revision: "", holder: null });
        }
        return;
      }
      if (draft === null) {
        if (live) {
          setOpened(draft);
        }
        return;
      }
      if (live) {
        setOffer(draft.scratch ?? null);
      }
      // Someone else's lock in force: only view. Otherwise take it.
      const foreign = draft.lock !== null && !draft.lock.mine;
      const lock = foreign ? draft.lock : await api.lock(workflow, csrf);
      if (live) {
        setOpened({
          document: draft.document,
          revision: draft.revision,
          holder: lock === null || lock.mine ? null : lock.holder,
          // The stored version is the active one itself: no draft beside it yet.
          live: draft.state === "active",
        });
      }
    })();
    return () => {
      live = false;
    };
  }, [api, workflow, csrf]);

  if (palette === undefined || opened === undefined) {
    return <Loading lang={lang} />;
  }
  if (palette === null || opened === null) {
    return <Unreachable lang={lang} />;
  }
  if (opened === "missing") {
    return (
      <Alert tone="warning">
        <Message>{text(lang, "draft.missing")}</Message>
      </Alert>
    );
  }
  const openScratch = async () => {
    const found = (await api.scratch?.(workflow)) ?? null;
    setOffer(null);
    if (found !== null && opened.holder === null) {
      setOpened({ ...opened, document: found.document });
      setGeneration((g) => g + 1);
    }
  };
  const dropScratch = () => {
    setOffer(null);
    void api.dropScratch?.(workflow, csrf);
  };
  const editing = (
    <DraftEditor
      key={generation}
      lang={lang}
      csrf={csrf}
      admin={admin}
      api={api}
      review={review}
      workflow={workflow}
      initial={opened.document}
      revision={opened.revision}
      storedActive={opened.live === true}
      holder={opened.holder}
      palette={palette}
      rename={rename}
      reload={reload}
      trial={trial}
      trialResult={trialResult}
      step={step}
    />
  );
  return (
    <>
      {offer !== null && opened.holder === null && (
        <Alert tone="info">
          <Message>
            {text(lang, "draft.scratchOffer", { at: new Date(offer.savedAt).toLocaleString(lang) })}
            {offer.baseRevision !== opened.revision ? " " + text(lang, "draft.scratchStale") : ""}
          </Message>
          <p className={classes.formActions}>
            <button type="button" className={classes.btn} data-pk-variant="primary" onClick={() => void openScratch()}>
              {text(lang, "draft.scratchOpen")}
            </button>
            <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={dropScratch}>
              {text(lang, "draft.scratchDrop")}
            </button>
          </p>
        </Alert>
      )}
      {editing}
    </>
  );
}

/** `?trial=<id>` of the address, once: the parameter is taken out at once. */
function trialOfAddress(): string | null {
  if (typeof window === "undefined") {
    return null;
  }
  const id = new URLSearchParams(window.location.search).get("trial");
  if (id !== null) {
    window.history.replaceState(null, "", window.location.pathname);
  }
  return id;
}

interface DraftEditorProps {
  readonly lang: Language;
  readonly csrf: string;
  readonly admin?: boolean;
  readonly api: DraftApi;
  readonly review: SubmitApi;
  readonly workflow: string;
  readonly initial: Definition;
  readonly revision: string;
  readonly holder: string | null;
  /** The stored version is the active version itself. */
  readonly storedActive?: boolean;
  readonly palette: Palette;
  readonly rename: (address: string, title: readonly [string, string]) => void;
  readonly reload: () => void;
  readonly trial?: string | null;
  readonly trialResult?: (id: string) => Promise<TrialOutcome | null>;
  /** The step to open from the start (`?step=` of the run view). */
  readonly step?: string | null;
}

function DraftEditor({ lang, csrf, admin = false, api, review, workflow, initial, revision, holder, storedActive = false, palette, rename, reload, trial = null, trialResult = testRunResult, step = null }: DraftEditorProps): ReactElement {
  // The run used a version; a step the draft no longer has is said, not opened.
  const [openStep] = useState(() => (step !== null && hasStep(initial, step) ? step : null));
  const [shown, setShown] = useState<TrialShown | null>(null);
  // "Erneut testen" and "Bis hier testen": handed to the test launcher.
  const [launch, setLaunch] = useState<LaunchRequest | null>(null);
  // The last test run stays the one to repeat after its panel closed, e.g.
  // for a change to a step ("Schritt bearbeiten", then Ctrl+Enter).
  const [lastRun, setLastRun] = useState<TrialShown | null>(null);
  useEffect(() => {
    if (shown !== null) {
      setLastRun(shown);
    }
  }, [shown]);
  const ask = (until: string | null, direct: boolean) => setLaunch((before) => ({ seq: (before?.seq ?? 0) + 1, until, direct }));
  const [trialRefused, setTrialRefused] = useState(false);
  useEffect(() => {
    if (trial === null) {
      return undefined;
    }
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    // While the test run walks, its steps so far are read again and again,
    // so the canvas follows it live (ADR 0226).
    const follow = () => {
      void trialResult(trial).then((outcome) => {
        if (!live || outcome === null) {
          return;
        }
        if (outcome.result.kind === "ok") {
          setShown({ trial: outcome.result.value, input: outcome.input, approval: outcome.approval, real: isReal(workflow), running: outcome.running === true });
          if (outcome.running === true) {
            timer = setTimeout(follow, TRIAL_POLL_MS);
          }
        } else {
          setTrialRefused(true);
        }
      });
    };
    follow();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [trial, trialResult]);
  // Whether the editor's list shows a finding that blocks the submission.
  const [blocking, setBlocking] = useState(false);
  // A stored draft opens as saved; a new one has not been saved yet.
  const [status, setStatus] = useState<Status>(revision === "" ? { kind: "idle" } : { kind: "saved", at: "" });
  // The definition as the editor holds it, and the saves so far (a stored
  // version counts as one): the submission works on the stored draft.
  const current = useRef<Definition>(initial);
  const evaluate = useMemo(() => evaluateWith(csrf), [csrf]);
  const [saves, setSaves] = useState(revision === "" ? 0 : 1);
  const stored = useRef(revision !== "");
  // The change the editor holds is kept as the scratch copy on the server.
  const kept = useRef(false);
  const [lockedBy, setLockedBy] = useState<string | null>(holder);
  const read = useRef(revision);
  const pending = useRef<Definition | null>(null);
  const busy = useRef(false);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const stopped = useRef(holder !== null);
  // The accounts flow-api offers this person (FLO-27-A5); it checks the choice again.
  const [accounts, setAccounts] = useState<readonly string[]>([]);
  // The workflows a subflow step may run: the library as this person sees it.
  const [workflows, setWorkflows] = useState<readonly { readonly workflow: string; readonly title: string; readonly status: string }[]>([]);
  useEffect(() => {
    let live = true;
    void (api.accounts?.() ?? Promise.resolve([])).then((found) => {
      if (live) {
        setAccounts(found);
      }
    });
    void (api.workflows?.() ?? Promise.resolve([])).then((found) => {
      if (live) {
        setWorkflows(found);
      }
    });
    return () => {
      live = false;
    };
  }, [api]);
  // Connections the person may choose for a step: those of the workflow's
  // folder they may use (FLO-12-A1). flow-api checks the use again on save.
  const [usable, setUsable] = useState<readonly UsableConnection[]>([]);
  const folder = workflowFolder(initial);
  useEffect(() => {
    let live = true;
    if (api.connections !== undefined && folder !== null) {
      void api.connections(folder).then((names) => {
        if (live) {
          setUsable(names);
        }
      });
    }
    return () => {
      live = false;
    };
  }, [api, folder]);

  // Who decides an approval is checked by flow-api against the roles, groups
  // and persons of the installation (FLO-30); its findings stand at the fields.
  const [remote, setRemote] = useState<readonly Problem[]>([]);
  const asked = useRef(0);
  const checkTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const checkAssignees = useCallback(
    (definition: Definition): void => {
      if (api.assignees === undefined) {
        return;
      }
      const ask = ++asked.current;
      void api.assignees(forStorage(definition), csrf, lang).then((found) => {
        if (ask === asked.current) {
          setRemote(found);
        }
      });
    },
    [api, csrf, lang],
  );
  useEffect(() => {
    checkAssignees(initial);
    return () => {
      asked.current += 1;
      clearTimeout(checkTimer.current);
    };
  }, [checkAssignees, initial]);

  const flush = useCallback(async (): Promise<void> => {
    if (busy.current || stopped.current || pending.current === null) {
      return;
    }
    const definition = pending.current;
    pending.current = null;
    busy.current = true;
    setStatus({ kind: "saving" });
    // An empty "Sonst" is not stored: flow-api refuses an empty step list.
    const saved: Saved = await api.save(workflow, forStorage(definition), read.current, csrf, lang);
    busy.current = false;
    stored.current = saved.kind === "saved";
    if (saved.kind === "saved") {
      if (read.current === "") {
        rename(editAddress(workflow), [text(lang, "page.newWorkflow"), text(lang, "page.editWorkflow")]);
      }
      read.current = saved.revision;
      setStatus({ kind: "saved", at: saved.at });
      setSaves((n) => n + 1);
      await flush();
    } else if (saved.kind === "conflict") {
      // Nothing more is sent: the change stays in this window (FLOW-DRAFT-CONFLICT).
      stopped.current = true;
      setStatus({ kind: "conflict", by: saved.by });
    } else if (saved.kind === "locked") {
      stopped.current = true;
      setLockedBy(saved.holder);
      setStatus({ kind: "idle" });
    } else if (saved.status === 422 && saved.issues > 0) {
      // Not yet a valid definition: the problems show under the canvas, and
      // the text is kept as the person's scratch copy (ADR 0215).
      const codes = saved.codes ?? [];
      const at = saved.firstPath ?? "";
      setStatus({ kind: "incomplete", codes, path: at });
      const keptNow = (await api.keepScratch?.(workflow, forStorage(definition), read.current, csrf)) === true;
      if (keptNow && pending.current === null) {
        kept.current = true;
        setStatus({ kind: "incomplete", codes, path: at, kept: true });
      }
    } else {
      setStatus({ kind: "refused", problem: saved.problem });
    }
  }, [api, workflow, csrf, lang, rename]);

  // Leaving the page with a change that is not stored asks first: an
  // incomplete draft is kept only in this window.
  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => {
      if (!stored.current && !kept.current && lockedBy === null) {
        event.preventDefault();
        event.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [lockedBy]);

  const changed = (definition: Definition): void => {
    current.current = definition;
    pending.current = definition;
    stored.current = false;
    kept.current = false;
    clearTimeout(timer.current);
    timer.current = setTimeout(() => void flush(), SAVE_DELAY_MS);
    clearTimeout(checkTimer.current);
    checkTimer.current = setTimeout(() => checkAssignees(definition), SAVE_DELAY_MS);
  };

  // Before a submission: save what is pending now, then tell whether the
  // stored draft is the one the editor shows.
  const prepare = useCallback(async (): Promise<boolean> => {
    clearTimeout(timer.current);
    while (busy.current) {
      await new Promise((done) => setTimeout(done, 50));
    }
    await flush();
    return stored.current && pending.current === null;
  }, [flush]);

  // The lock: renewed while the page stays open, ended when it is left.
  useEffect(() => {
    if (holder !== null) {
      return undefined;
    }
    const renew = setInterval(() => {
      if (read.current === "" || stopped.current) {
        return;
      }
      void api.lock(workflow, csrf).then((lock) => {
        if (lock !== null && !lock.mine) {
          stopped.current = true;
          setLockedBy(lock.holder);
        }
      });
    }, RENEW_MS);
    const leave = () => {
      if (read.current !== "" && !stopped.current) {
        api.release(workflow, csrf);
      }
    };
    window.addEventListener("pagehide", leave);
    return () => {
      clearInterval(renew);
      clearTimeout(timer.current);
      window.removeEventListener("pagehide", leave);
      leave();
    };
  }, [api, workflow, csrf, holder]);

  return (
    <div className={`${classes.stack} flow-editor-page`}>
      {trialRefused && (
        <Alert tone="error">
          <Message>{text(lang, "trial.refused")}</Message>
        </Alert>
      )}
      {status.kind === "conflict" && (
        <ErrorBlock
          lang={lang}
          parts={{
            what: text(lang, "draft.conflict", { name: status.by === "" ? text(lang, "draft.someone") : status.by }),
            consequence: text(lang, "draft.conflictConsequence"),
            todo: text(lang, "draft.conflictTodo"),
            reference: "",
          }}
        >
          <button type="button" className={classes.btn} onClick={reload}>
            {text(lang, "draft.reload")}
          </button>
        </ErrorBlock>
      )}
      {status.kind === "refused" && (
        <Alert tone="error">
          <Message>{status.problem === "" ? text(lang, "unreachable.text") : `${text(lang, "draft.notSaved")} ${status.problem}`}</Message>
        </Alert>
      )}
      {step !== null && openStep === null && (
        <Alert tone="warning">
          <Message>{text(lang, "editor.stepGone", { step })}</Message>
        </Alert>
      )}
      <Editor
        lang={lang}
        initial={initial}
        startAt={openStep}
        blocks={palette.blocks}
        hidden={palette.hidden}
        accounts={accounts}
        workflows={workflows}
        onChange={changed}
        lockedBy={lockedBy}
        connections={usable}
        manageConnections={admin}
        remoteProblems={remote}
        refusedCodes={status.kind === "incomplete" ? status.codes : NO_CODES}
        refusedAt={status.kind === "incomplete" ? (status.path ?? "") : ""}
        onBlocking={setBlocking}
        unsaved={(status.kind === "incomplete" && status.kept !== true) || status.kind === "refused"}
        saveState={<StatusLine
            lang={lang}
            status={status}
            active={workflows.some((w) => w.workflow === workflow && w.status === "active")}
            storedActive={storedActive}
            place={(path) => placeOf(current.current, path, palette.blocks, lang)}
          />}
        trial={shown}
        onCloseTrial={() => setShown(null)}
        onRerun={() => ask(null, true)}
        onTestUntil={(id) => ask(id, true)}
        carry={{ workflow, restore: trial !== null }}
        evaluate={evaluate}
        draftActions={
          <div className="flow-editor-actions">
          <TestLauncher lang={lang} csrf={csrf} workflow={workflow} prepare={prepare} last={shown ?? lastRun} definition={() => current.current} blocks={palette.blocks} request={launch} />
          <EditorSubmit
            lang={lang}
            csrf={csrf}
            workflow={workflow}
            api={review}
            current={() => JSON.stringify(forStorage(current.current), null, 2)}
            prepare={prepare}
            saves={saves}
            blocked={status.kind === "incomplete" || blocking ? "definition_invalid" : storedActive && saves === 1 ? "no_draft" : null}
          />
          </div>
        }
      />
    </div>
  );
}

function StatusLine({
  lang,
  status,
  active,
  storedActive = false,
  place,
}: {
  readonly lang: Language;
  readonly status: Status;
  readonly active: boolean;
  /** The stored version is the active one itself: no draft waits beside it. */
  readonly storedActive?: boolean;
  /** The step and field flow-api's first finding points at. */
  readonly place: (path: string) => Place | null;
}): ReactElement {
  let shown = "";
  if (status.kind === "saving") {
    shown = text(lang, "draft.saving");
  } else if (status.kind === "saved" && status.at === "") {
    // As opened: saved before; an active workflow says that its version stays active.
    shown = active ? "" : text(lang, "draft.saved", { time: "" }).trim();
  } else if (status.kind === "saved") {
    const at = new Date(status.at);
    const time = Number.isNaN(at.getTime()) ? "" : at.toLocaleTimeString(lang, { hour: "2-digit", minute: "2-digit" });
    shown = text(lang, "draft.saved", { time });
  } else if (status.kind === "incomplete") {
    shown = incompleteLine(lang, status.codes, place(status.path ?? "")) + (status.kept === true ? " " + text(lang, "draft.scratchKept") : "");
  }
  return (
    <>
      <p role="status" className="flow-draft-status" hidden={shown === "" && active} title={shown === "" ? undefined : shown}>
        {shown}
      </p>
      {/* A change of an active workflow is a draft beside it until its review. */}
      {shown === "" && active && (
        <p className="flow-draft-status" title={text(lang, storedActive ? "draft.isActive" : "draft.activeStays")}>
          <Badge text={text(lang, "status.active")} tone="success" /> {text(lang, storedActive ? "draft.isActive" : "draft.activeStays")}
        </p>
      )}
    </>
  );
}

const NO_CODES: readonly string[] = [];

/** Findings of a value that is not there. */
const MISSING: ReadonlySet<string> = new Set(["FLOW-SCHEMA-REQUIRED", "FLOW-REQUIRED-MISSING"]);

/** Findings about who the run runs as: settled under "Weitere Einstellungen › Identität". */
const IDENTITY = /^FLOW-(IDENTITY-|SCHEDULE-NO-SA$|EVENT-NO-SA$)/;
const SECTION_TOO_LONG = "FLOW-IDENTITY-SECTION-TOO-LONG";

/**
 * Why a draft is not saved yet, in the words of the reason: only the account
 * the run needs, one named finding, or what is still missing.
 */
/** A step and one of its fields, by the names the person sees. */
export interface Place {
  readonly step: string;
  readonly field: string;
}

/**
 * The step and field a finding of flow-api points at (`/spec/steps/1/input/to`),
 * by their names in the editor; null when the pointer names no step.
 */
export function placeOf(definition: Definition, pointer: string, blocks: readonly BlockChoice[], lang: Language): Place | null {
  const parts = pointer.split("/").slice(1).map((p) => p.replace(/~1/g, "/").replace(/~0/g, "~"));
  let at: unknown = definition;
  let step: Readonly<Record<string, unknown>> | null = null;
  let rest: string[] = [];
  for (const [n, part] of parts.entries()) {
    at = Array.isArray(at) ? at[Number(part)] : at !== null && typeof at === "object" ? (at as Record<string, unknown>)[part] : undefined;
    if (at === undefined) {
      break;
    }
    if (at !== null && typeof at === "object" && !Array.isArray(at) && typeof (at as Record<string, unknown>).type === "string" && typeof (at as Record<string, unknown>).id === "string") {
      step = at as Readonly<Record<string, unknown>>;
      rest = parts.slice(n + 1);
    }
  }
  if (step === null) {
    return null;
  }
  const block = blocks.find((b) => b.type === step.type);
  const title = typeof step.title === "string" && step.title.trim() !== "" ? step.title.trim() : (block?.name ?? String(step.id));
  // Settings of a provider live under `input` or `config`; built-in ones on the step.
  const name = (rest[0] === "input" || rest[0] === "config") && block?.settings !== "step" ? (rest[1] ?? "") : (rest[0] ?? "");
  const field = name === "" ? "" : (fieldsOf(block?.schema, lang).find((f) => f.name === name)?.label ?? "");
  return { step: title, field };
}

export function incompleteLine(lang: Language, codes: readonly string[], place: Place | null = null): string {
  // The length of a person's run is no matter of a missing account: its own reason.
  if (codes.length > 0 && codes.every((c) => c === SECTION_TOO_LONG)) {
    return text(lang, "draft.incompleteTooLong");
  }
  if (codes.length > 0 && codes.every((c) => IDENTITY.test(c) && c !== SECTION_TOO_LONG)) {
    return text(lang, "draft.incompleteIdentity");
  }
  // The first finding names its step and field: "In „Freigabe“ fehlt „Wer entscheidet“."
  if (place !== null && place.field !== "" && codes[0] !== undefined && MISSING.has(codes[0])) {
    return text(lang, "draft.incompleteMissing", { step: place.step, field: place.field });
  }
  if (codes.length === 1 && codes[0] !== undefined) {
    const what = validationMessage(lang, codes[0], {}).what;
    // A sentence that needs the place of the finding, or an unknown code, says too little here.
    if (what !== "" && !what.includes("{") && what !== text(lang, "validation.unknown")) {
      return place === null ? text(lang, "draft.incompleteOne", { what }) : text(lang, "draft.incompleteOneAt", { what, step: place.step });
    }
  }
  if (place !== null) {
    return place.field === ""
      ? text(lang, "draft.incompleteAtStep", { step: place.step })
      : text(lang, "draft.incompleteAtField", { step: place.step, field: place.field });
  }
  return text(lang, "draft.incomplete");
}

/** The folder of a definition as an access path "/a/b", or null without one. */
export function workflowFolder(definition: Definition): string | null {
  const meta = definition.metadata;
  const folder = meta !== null && typeof meta === "object" && !Array.isArray(meta) ? (meta as Record<string, unknown>).folder : undefined;
  return typeof folder === "string" && FOLDER.test(folder) ? `/${folder}` : null;
}

/** `?folder=` of the page's address, if any. */
function folderOfAddress(): string | null {
  try {
    return new URLSearchParams(window.location.search).get("folder");
  } catch {
    return null;
  }
}

function replaceAddress(address: string, title: readonly [string, string]): void {
  window.history.replaceState(null, "", address);
  retitle(title[0], title[1]);
}

/** The frame's title of the page, in the tab and as its heading, now that the page is another one. */
export function retitle(from: string, to: string): void {
  document.title = document.title.replace(from, to);
  for (const heading of document.querySelectorAll("h1")) {
    if (heading.textContent?.trim() === from) {
      heading.textContent = to;
    }
  }
}

function reloadPage(): void {
  window.location.reload();
}

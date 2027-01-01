import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { classes, type Language } from "@papaia/kit";
import { text, type TextKey } from "./i18n";
import { Alert, Badge, Dialog, Empty, Grid, Icon, List, ListRow, Loading, Menu, Message, type MenuItem, type Tone } from "./kit";
import { AccessDialog, type AccessOps } from "./FolderAccess";
import { PrincipalInput } from "./PrincipalInput";
import { directoryWith, type Directory } from "./directoryApi";
import { CopyDialog, FolderTree, MoveDialog, NewFolderDialog, RenameFolderDialog, treeNodes } from "./FolderManagement";
import { addBinding, addDataOwner, copyWorkflow, createFolder, moveWorkflow, readBindings, readDesignations, readFolders, renameFolder, revokeBinding, revokeDesignation, folderName, type Folder, type FolderList, type Outcome as FolderOutcome } from "./folderApi";
import { folderText, formatWhen, kindLabel, TRIGGER_KINDS, triggerLabels } from "./labels";
import { BUNDLE_MAX_BYTES, exportBundle, importBundle, save, type Imported } from "./bundleApi";
import { readFavourites, toggleFavourite } from "./favourites";
import { saveTemplate } from "./startApi";
import { iconOf } from "./workflowIcons";
import { useMedia } from "./media";
import { SubmitDialog } from "./SubmitDialogLazy";
import { reasonText, waitingLine } from "./submitText";
import { isReason, submitApi, type Preview, type SubmitApi } from "./submitApi";
import {
  endOfDay,
  LEVELS,
  readLibrary,
  readLibraryFigures,
  readShares,
  revokeShare,
  share,
  STATUSES,
  withoutCheckFolder,
  type Filter,
  type Item,
  type Level,
  type Listing,
  type Outcome,
  type RunFigures,
  type Share,
  type ShareRequest,
  type Status,
} from "./libraryApi";

/** How long the search waits after the last key before it asks again. */
const SEARCH_PAUSE = 350;

// The tone of a workflow's state badge: active is good, a rejected draft needs
// attention, a submission waits; the rest is neutral.
const STATUS_TONES: Readonly<Record<Status, Tone>> = {
  draft: "neutral",
  in_review: "info",
  approved: "info",
  active: "success",
  rejected: "warning",
  archived: "neutral",
};

export interface LibraryProps {
  readonly lang: Language;
  readonly csrf: string;
  readonly read?: (filter: Filter) => Promise<Listing | null>;
  readonly send?: (request: ShareRequest, csrf: string) => Promise<Outcome>;
  /** The shares of a workflow and the way to end one. */
  readonly shares?: ShareOps;
  /** Names persons and groups in the dialogs; the default asks flow-api. */
  readonly directory?: Directory | undefined;
  /** Submission for review (FL-06); flow-api decides. */
  readonly review?: SubmitApi;
  readonly bundles?: { readonly take: typeof exportBundle; readonly bring: typeof importBundle; readonly keep: typeof save };
  /** Keeping the active version as an own template (ADR 0189). */
  readonly keepTemplate?: typeof saveTemplate;
  /** Runs and failed share per workflow for the columns (#66 study). */
  readonly figuresOf?: () => Promise<ReadonlyMap<string, RunFigures>>;
  /** The folders the person sees, empty ones included (ADR 0210). */
  readonly folders?: () => Promise<FolderList | null>;
  /** The folders to move or copy a workflow into. */
  readonly targets?: () => Promise<FolderList | null>;
  readonly folderOps?: FolderOps;
  /** Reads and changes who has which role in a folder, with the session's CSRF token. */
  readonly accessOps?: (csrf: string) => AccessOps;
  /** Opens an address, e.g. the editor of a copy. */
  readonly go?: (href: string) => void;
}

/** What the library changes about folders over flow-api (folderApi). */
export interface FolderOps {
  readonly create: (path: string, csrf: string) => Promise<FolderOutcome>;
  readonly rename: (path: string, title: string, csrf: string) => Promise<FolderOutcome>;
  readonly move: (workflow: string, folder: string, csrf: string) => Promise<FolderOutcome>;
  readonly copy: (workflow: string, name: string, folder: string, csrf: string) => Promise<FolderOutcome>;
}

const FOLDER_OPS: FolderOps = { create: createFolder, rename: renameFolder, move: moveWorkflow, copy: copyWorkflow };

const ACCESS_OPS = (csrf: string): AccessOps => ({
  list: (folder) => readBindings(folder),
  add: (folder, kind, subject, role) => addBinding(folder, kind, subject, role, csrf),
  revoke: (id) => revokeBinding(id, csrf),
  named: {
    list: (folder) => readDesignations(folder),
    add: (folder, person) => addDataOwner(folder, person, csrf),
    revoke: (id) => revokeDesignation(id, csrf),
  },
});

/** What the share dialog reads and ends over flow-api (libraryApi). */
export interface ShareOps {
  readonly list: (workflow: string) => Promise<readonly Share[] | null>;
  readonly revoke: (id: number, csrf: string) => Promise<Outcome>;
}

const SHARE_OPS: ShareOps = { list: (workflow) => readShares(workflow), revoke: (id, csrf) => revokeShare(id, csrf) };

const VIEWED = () => readFolders("view");
const TARGETS = () => readFolders("create");

function goTo(href: string): void {
  window.location.assign(href);
}

const REVIEW = submitApi();

const BUNDLES = { take: exportBundle, bring: importBundle, keep: save };

const EMPTY: Filter = { q: "", status: "", trigger: "", folder: "" };

// Where the nine columns of the table fit beside the navigation; below, each
// workflow is a row of the kit's list with its columns as the meta line.
export const LIBRARY_TABLE_QUERY = "(min-width: 1100px)";

// The library of workflows (FL-03): search and filters above, the folders as
// a tree with a menu for their owner (ADR 0210), the table of the kit with
// the state as a badge and the further actions of each row in its menu
// (moving and copying among them); the title opens the editor and
// "Neuer Ablauf" (the frame's primary action) the editor on a new draft.
// Every right is checked by flow-api; the page only shows what the API answers.
export function Library({
  lang,
  csrf,
  read = readLibrary,
  send = share,
  shares = SHARE_OPS,
  directory,
  review = REVIEW,
  bundles = BUNDLES,
  keepTemplate = saveTemplate,
  figuresOf = readLibraryFigures,
  folders = VIEWED,
  targets = TARGETS,
  folderOps = FOLDER_OPS,
  accessOps = ACCESS_OPS,
  go = goTo,
}: LibraryProps) {
  const access = useMemo(() => accessOps(csrf), [accessOps, csrf]);
  const [accessing, setAccessing] = useState<Folder | null>(null);
  const [folderList, setFolderList] = useState<FolderList | null>(null);
  const loadFolders = useCallback(() => {
    void folders().then(setFolderList);
  }, [folders]);
  useEffect(loadFolders, [loadFolders]);
  const [creatingBelow, setCreatingBelow] = useState<string | null>(null);
  const [renaming, setRenaming] = useState<Folder | null>(null);
  const [moving, setMoving] = useState<Item | null>(null);
  const [copying, setCopying] = useState<Item | null>(null);
  const unnamed = useRef(false);
  const [runFigures, setRunFigures] = useState<ReadonlyMap<string, RunFigures>>(() => new Map());
  useEffect(() => {
    let live = true;
    void figuresOf().then((found) => {
      if (live) {
        setRunFigures(found);
      }
    });
    return () => {
      live = false;
    };
  }, [figuresOf]);
  const [filter, setFilter] = useState<Filter>(EMPTY);
  const [draft, setDraft] = useState<Filter>(EMPTY);
  const [listing, setListing] = useState<Listing | null | undefined>(undefined);
  const [favourites, setFavourites] = useState<ReadonlySet<string>>(() => readFavourites());
  const [onlyFavourites, setOnlyFavourites] = useState(false);
  const [importing, setImporting] = useState(false);
  const [sharing, setSharing] = useState<Item | null>(null);
  const [templating, setTemplating] = useState<Item | null>(null);
  const [submitting, setSubmitting] = useState<{ readonly item: Item; readonly definition: string; readonly preview: Preview } | null>(null);
  const [notice, setNotice] = useState<{ readonly tone: "success" | "warning" | "error"; readonly text: string } | null>(null);

  const load = useCallback(() => {
    setListing(undefined);
    void read(filter).then((answer) => setListing(answer === null ? null : withoutCheckFolder(answer)));
  }, [read, filter]);
  useEffect(load, [load]);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    setFilter(draft);
  };
  // A choice applies at once; the search applies on Enter or after a short pause.
  const choose = (next: Filter) => {
    setDraft(next);
    setFilter(next);
  };
  useEffect(() => {
    if (draft.q === filter.q) {
      return undefined;
    }
    const pause = setTimeout(() => setFilter((current) => ({ ...current, q: draft.q })), SEARCH_PAUSE);
    return () => clearTimeout(pause);
  }, [draft.q, filter.q]);

  // The row action "Zur Prüfung einreichen": the stored draft, flow-api's
  // preview of its submission, then the dialog of the editor.
  const startSubmit = async (item: Item) => {
    setNotice(null);
    const definition = await review.stored(item.workflow);
    const preview = definition === null ? null : await review.preview(definition, csrf);
    if (definition === null || preview === null) {
      setNotice({ tone: "error", text: text(lang, "unreachable.text") });
    } else if (!preview.allowed && preview.reason !== null && preview.reason !== "deputy_missing") {
      setNotice({ tone: "warning", text: reasonText(lang, preview.reason) });
    } else {
      setSubmitting({ item, definition, preview });
    }
  };

  return (
    <div>
      <form role="search" onSubmit={submit}>
        <Grid min="sm">
          <div className={classes.field}>
            <label htmlFor="library-q">{text(lang, "library.search")}</label>
            <input id="library-q" type="search" maxLength={200} value={draft.q} onChange={(e) => setDraft({ ...draft, q: e.target.value })} />
          </div>
          <div className={classes.field}>
            <label htmlFor="library-status">{text(lang, "library.status")}</label>
            <select id="library-status" value={draft.status} onChange={(e) => choose({ ...draft, status: e.target.value as Filter["status"] })}>
              <option value="">{text(lang, "library.all")}</option>
              {STATUSES.map((s) => (
                <option key={s} value={s}>
                  {text(lang, `status.${s}` as TextKey)}
                </option>
              ))}
            </select>
          </div>
          <div className={classes.field}>
            <label htmlFor="library-trigger">{text(lang, "library.trigger")}</label>
            <select id="library-trigger" value={draft.trigger} onChange={(e) => choose({ ...draft, trigger: e.target.value })}>
              <option value="">{text(lang, "library.all")}</option>
              {TRIGGER_KINDS.map((k) => (
                <option key={k} value={k}>
                  {kindLabel(lang, k)}
                </option>
              ))}
            </select>
          </div>
          <div className={classes.field}>
            <label className="flow-test-check" htmlFor="library-favourites">
              <input id="library-favourites" type="checkbox" checked={onlyFavourites} onChange={(e) => setOnlyFavourites(e.target.checked)} /> {text(lang, "library.onlyFavourites")}
            </label>
          </div>
        </Grid>
        {(filter.tag ?? "") !== "" && (
          <p>
            {text(lang, "library.tagFilter", { tag: filter.tag ?? "" })}{" "}
            <button type="button" className={classes.btn} data-pk-variant="ghost" onClick={() => choose({ ...draft, tag: "" })}>
              {text(lang, "library.tagClear")}
            </button>
          </p>
        )}
      </form>
      <p className="flow-library-tools">
        <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={() => setImporting(true)}>
          {text(lang, "bundle.import")}
        </button>
        <a className={classes.btn} data-pk-variant="ghost" href="/workflows/requests">
          {text(lang, "requests.open")}
        </a>
      </p>
      {importing && (
        <ImportDialog
          lang={lang}
          bring={(file) => bundles.bring(file, csrf)}
          close={(changed) => {
            setImporting(false);
            if (changed) {
              load();
            }
          }}
        />
      )}
      {listing === undefined && <Loading lang={lang} />}
      {listing === null && (
        <Alert tone="error">
          <Message>{text(lang, "unreachable.text")}</Message>
          <button type="button" className={classes.btn} onClick={load}>
            {text(lang, "unreachable.retry")}
          </button>
        </Alert>
      )}
      {listing && (
        <Results
          lang={lang}
          listing={ordered(listing, favourites, onlyFavourites)}
          figures={runFigures}
          favourites={favourites}
          star={(item) => setFavourites((old) => toggleFavourite(old, item.workflow))}
          tag={(tag) => choose({ ...draft, tag })}
          download={(item) =>
            void bundles.take(item.workflow).then((file) => {
              if (file === null) {
                setNotice({ tone: "error", text: text(lang, "bundle.exportRefused") });
              } else {
                bundles.keep(item.workflow, file);
              }
            })
          }
          folder={filter.folder}
          pick={(folder) => {
            setDraft({ ...draft, folder });
            setFilter({ ...filter, folder });
          }}
          tree={folderList}
          createBelow={setCreatingBelow}
          rename={setRenaming}
          access={setAccessing}
          move={setMoving}
          copy={setCopying}
          share={setSharing}
          template={setTemplating}
          submit={(item) => void startSubmit(item)}
        />
      )}
      {notice !== null && (
        <Alert tone={notice.tone}>
          <Message>{notice.text}</Message>
        </Alert>
      )}
      {submitting !== null && (
        <SubmitDialog
          lang={lang}
          csrf={csrf}
          name={submitting.item.title === "" ? submitting.item.workflow : submitting.item.title}
          definition={submitting.definition}
          preview={submitting.preview}
          api={review}
          onCancel={() => setSubmitting(null)}
          onDone={(done) => {
            setSubmitting(null);
            setNotice({ tone: "success", text: text(lang, "submit.done", { status: waitingLine(lang, done) }) });
            load();
          }}
        />
      )}
      {templating !== null && (
        <TemplateDialog
          lang={lang}
          item={templating}
          close={(saved) => {
            setTemplating(null);
            if (saved) {
              setNotice({ tone: "success", text: text(lang, "templates.saved") });
            }
          }}
          keep={(request) => keepTemplate(templating.workflow, request, csrf, lang)}
        />
      )}
      {sharing !== null && (
        <ShareDialog
          lang={lang}
          item={sharing}
          close={() => setSharing(null)}
          send={(request) => send(request, csrf)}
          list={shares.list}
          revoke={(id) => shares.revoke(id, csrf)}
          directory={directory}
        />
      )}
      {creatingBelow !== null && (
        <NewFolderDialog
          lang={lang}
          parent={creatingBelow}
          create={async (path, title) => {
            const made = await folderOps.create(path, csrf);
            if (!made.ok || title.trim() === "") {
              return made;
            }
            // Two calls: the folder stands even when its name could not be set.
            unnamed.current = !(await folderOps.rename(path, title, csrf)).ok;
            return { ok: true };
          }}
          close={(created) => {
            setCreatingBelow(null);
            if (created !== null) {
              const partly = unnamed.current;
              unnamed.current = false;
              setNotice(
                partly
                  ? { tone: "warning", text: text(lang, "folder.createdNoTitle", { path: created }) }
                  : { tone: "success", text: text(lang, "folder.created", { path: created }) },
              );
              loadFolders();
            }
          }}
        />
      )}
      {accessing !== null && <AccessDialog lang={lang} folder={accessing} ops={access} close={() => setAccessing(null)} />}
      {renaming !== null && (
        <RenameFolderDialog
          lang={lang}
          folder={renaming}
          rename={(title) => folderOps.rename(renaming.path, title, csrf)}
          close={(renamed) => {
            setRenaming(null);
            if (renamed) {
              setNotice({ tone: "success", text: text(lang, "folder.renamed") });
              loadFolders();
            }
          }}
        />
      )}
      {moving !== null && (
        <MoveDialog
          lang={lang}
          item={moving}
          load={targets}
          move={(folder) => folderOps.move(moving.workflow, folder, csrf)}
          close={(moved) => {
            const active = moving.has_active === true;
            setMoving(null);
            if (moved !== null) {
              const name = shownName(folderList, moved);
              setNotice({ tone: "success", text: text(lang, active ? "move.doneActive" : "move.done", { folder: name }) });
              load();
            }
          }}
        />
      )}
      {copying !== null && (
        <CopyDialog
          lang={lang}
          item={copying}
          load={targets}
          copy={(name, folder) => folderOps.copy(copying.workflow, name, folder, csrf)}
          close={(copied) => {
            setCopying(null);
            if (copied !== null) {
              go(`/workflows/${encodeURIComponent(copied)}/edit`);
            }
          }}
        />
      )}
    </div>
  );
}

/** The display name of a folder the tree knows, else its path. */
function shownName(list: FolderList | null, path: string): string {
  const found = list?.folders.find((f) => f.path === path);
  return found === undefined ? path : folderName(found);
}

/** Favourites first, in the order flow-api gave; only them when asked. */
function ordered(listing: Listing, favourites: ReadonlySet<string>, only: boolean): Listing {
  const first = listing.workflows.filter((w) => favourites.has(w.workflow));
  const rest = only ? [] : listing.workflows.filter((w) => !favourites.has(w.workflow));
  return { ...listing, workflows: [...first, ...rest] };
}

interface ResultsProps {
  readonly lang: Language;
  readonly listing: Listing;
  readonly figures: ReadonlyMap<string, RunFigures>;
  readonly favourites: ReadonlySet<string>;
  readonly star: (item: Item) => void;
  readonly tag: (tag: string) => void;
  readonly download: (item: Item) => void;
  readonly folder: string;
  readonly pick: (folder: string) => void;
  /** The folders the person sees; null while flow-api gave none. */
  readonly tree?: FolderList | null;
  readonly createBelow?: (parent: string) => void;
  readonly rename?: (folder: Folder) => void;
  readonly access?: ((folder: Folder) => void) | undefined;
  readonly move?: (item: Item) => void;
  readonly copy?: (item: Item) => void;
  readonly share: (item: Item) => void;
  readonly template?: (item: Item) => void;
  readonly submit: (item: Item) => void;
}

// The columns of the table; each sorts the rows by its header (#66 study, 10 of 100).
/**
 * The owner as a person reads it: the display name flow-api gives; without
 * one "Unbekannte Person", never the id or a mail address.
 */
function ownerOf(lang: Language, item: Item): string {
  if (item.owner === "") {
    return "";
  }
  return item.owner_name !== undefined && item.owner_name !== "" ? item.owner_name : text(lang, "library.ownerUnknown");
}

/** The owner with the start of the id as its title when the directory names nobody. */
function Owner({ lang, item }: { readonly lang: Language; readonly item: Item }) {
  const shown = ownerOf(lang, item);
  const unknown = item.owner !== "" && (item.owner_name === undefined || item.owner_name === "");
  return unknown ? <span title={text(lang, "library.ownerId", { id: item.owner.slice(0, 8) })}>{shown}</span> : <>{shown}</>;
}

const COLUMNS = ["title", "status", "trigger", "lastRun", "owner", "folder", "runs", "failureRate"] as const;
type Column = (typeof COLUMNS)[number];
const NUMERIC: ReadonlySet<Column> = new Set(["runs", "failureRate"]);

export interface Sort {
  readonly column: Column;
  readonly descending: boolean;
}

/** The rows in the order of `sort`; an empty value (no run, no share) last either way. */
export function sorted(lang: Language, items: readonly Item[], sort: Sort | null, figures: ReadonlyMap<string, RunFigures>): readonly Item[] {
  if (sort === null) {
    return items;
  }
  const value = (item: Item): string | number | null => {
    switch (sort.column) {
      case "title":
        return item.title;
      case "status":
        return STATUSES.indexOf(item.status);
      case "trigger":
        return triggerLabels(lang, item.triggers) || null;
      case "lastRun":
        return item.last_run === null ? null : Date.parse(item.last_run.started_at);
      case "owner":
        return ownerOf(lang, item) || null;
      case "folder":
        return item.folder || null;
      case "runs":
        return figures.get(item.workflow)?.runs ?? null;
      case "failureRate":
        return figures.get(item.workflow)?.failureRate ?? null;
    }
  };
  const compare = (a: string | number, b: string | number) =>
    typeof a === "number" && typeof b === "number" ? a - b : String(a).localeCompare(String(b), lang, { sensitivity: "base" });
  return [...items].sort((x, y) => {
    const a = value(x);
    const b = value(y);
    if (a === null || b === null) {
      return a === b ? 0 : a === null ? 1 : -1;
    }
    return sort.descending ? compare(b, a) : compare(a, b);
  });
}

function Results({
  lang,
  listing,
  figures,
  folder,
  pick,
  tree = null,
  createBelow = () => undefined,
  rename = () => undefined,
  access,
  move,
  copy,
  share: open,
  template,
  submit,
  favourites,
  star,
  tag,
  download,
}: ResultsProps) {
  const [sort, setSort] = useState<Sort | null>(null);
  const rows = sorted(lang, listing.workflows, sort, figures);
  const by = (column: Column) =>
    setSort((now) => (now?.column === column ? { column, descending: !now.descending } : { column, descending: NUMERIC.has(column) }));
  const runs = (item: Item) => {
    const found = figures.get(item.workflow);
    return found === undefined ? "–" : found.runs.toLocaleString(lang);
  };
  const rate = (item: Item) => {
    const found = figures.get(item.workflow)?.failureRate;
    return found === null || found === undefined ? "–" : `${(found * 100).toLocaleString(lang, { maximumFractionDigits: 1 })} %`;
  };
  const starButton = (item: Item) => (
    <button
      type="button"
      className={`${classes.btn} flow-favourite`}
      data-pk-variant="ghost"
      aria-pressed={favourites.has(item.workflow)}
      aria-label={text(lang, "library.favourite", { title: item.title })}
      onClick={() => star(item)}
    >
      {/* The pin says it, the name says which: "Urlaubsantrag merken", pressed or not. */}
      <Icon name="pin" />
    </button>
  );
  const tags = (item: Item) =>
    (item.tags ?? []).length === 0 ? null : (
      <span className="flow-tags">
        {(item.tags ?? []).map((t) => (
          <button key={t} type="button" className="flow-tag" aria-label={text(lang, "library.tagShow", { tag: t })} onClick={() => tag(t)}>
            {t}
          </button>
        ))}
      </span>
    );
  const wide = useMedia(LIBRARY_TABLE_QUERY, true);
  const lastRun = (item: Item) =>
    item.last_run === null ? "–" : formatWhen(lang, item.last_run.started_at);
  const menu = (item: Item) => {
    const items: MenuItem[] = [{ label: text(lang, "share.action"), onSelect: () => open(item) }];
    const label = text(lang, item.status === "rejected" ? "submit.again" : "submit.action");
    if (item.may_submit === true) {
      items.push({ label, onSelect: () => submit(item) });
    } else if (isReason(item.reason) && item.reason !== "no_draft") {
      // Disabled with the reason flow-api gave; a row without a new draft has no such action.
      items.push({ label, onSelect: () => undefined, disabledReason: reasonText(lang, item.reason) });
    }
    // Last: submitting keeps its place right after sharing.
    if (item.status === "active" && template !== undefined) {
      // flow-api decides: only an admin of the folder keeps a template (ADR 0189).
      items.push({ label: text(lang, "templates.save"), onSelect: () => template(item) });
    }
    // Moving and copying need the own right in the folder, never a share (ADR 0156, 0210).
    const noRight = item.may_edit === false ? { disabledReason: text(lang, "move.noRight") } : {};
    if (move !== undefined) {
      items.push({ label: text(lang, "move.action.menu"), onSelect: () => move(item), ...noRight });
    }
    if (copy !== undefined) {
      items.push({ label: text(lang, "copy.action.menu"), onSelect: () => copy(item), ...noRight });
    }
    items.push({ label: text(lang, "bundle.export"), onSelect: () => download(item) });
    return <Menu label={text(lang, "library.more", { title: item.title })} items={items} />;
  };
  return (
    <div>
      <FolderTree
        lang={lang}
        nodes={treeNodes(tree, listing.folders)}
        chosen={folder}
        pick={pick}
        createBelow={createBelow}
        rename={rename}
        access={access}
        mayCreateTop={tree?.may_create_top === true}
      />
      {listing.workflows.length === 0 ? (
        <Empty text={text(lang, "library.empty")} symbol="flow" />
      ) : !wide ? (
        <List label={text(lang, "library.table")}>
          {listing.workflows.map((item) => (
            <ListRow
              key={item.workflow}
              primary={item.title}
              href={`/workflows/${encodeURIComponent(item.workflow)}/edit`}
              symbol={iconOf(item.icon)}
              meta={
                <>
                  {tags(item)}
                  <Badge text={text(lang, `status.${item.status}` as TextKey)} tone={STATUS_TONES[item.status]} />
                  {" · "}
                  {triggerLabels(lang, item.triggers) || "–"}
                  {" · "}
                  {text(lang, "library.lastRun", { when: lastRun(item) })}
                  {" · "}
                  <Owner lang={lang} item={item} />
                  {" · "}
                  {text(lang, "library.folder", { folder: folderText(item.folder) })}
                  {figures.has(item.workflow) && (
                    <>
                      {" · "}
                      {text(lang, "library.runsShort", { n: runs(item), rate: rate(item) })}
                    </>
                  )}
                </>
              }
              trail={
                <span className="flow-trail">
                  {starButton(item)}
                  {menu(item)}
                </span>
              }
            />
          ))}
        </List>
      ) : (
        <div className={classes.tableScroll} tabIndex={0} aria-label={text(lang, "library.table")}>
          <table className={classes.table}>
            <thead>
              <tr>
                {COLUMNS.map((c) => (
                  <th
                    key={c}
                    scope="col"
                    className={NUMERIC.has(c) ? classes.num : undefined}
                    aria-sort={sort?.column === c ? (sort.descending ? "descending" : "ascending") : undefined}
                  >
                    <button type="button" aria-label={text(lang, "library.sortBy", { column: text(lang, `column.${c}` as TextKey) })} onClick={() => by(c)}>
                      {text(lang, `column.${c}` as TextKey)}
                    </button>
                  </th>
                ))}
                <th scope="col">
                  <span className={classes.srOnly}>{text(lang, "share.action")}</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((item) => (
                <tr key={item.workflow}>
                  <td>
                    {/* Pin and symbol stay at the start; a long title wraps in its own column (feedback 2026-12-29). */}
                    <div className="flow-library-name">
                      {starButton(item)}
                      <div className="flow-library-words">
                        <a href={`/workflows/${encodeURIComponent(item.workflow)}/edit`} aria-label={text(lang, "library.editTitle", { title: item.title })} className="flow-library-title">
                          <Icon name={iconOf(item.icon)} />
                          <span>{item.title}</span>
                        </a>
                        {tags(item)}
                      </div>
                    </div>
                  </td>
                  <td>
                    <Badge text={text(lang, `status.${item.status}` as TextKey)} tone={STATUS_TONES[item.status]} />
                    {item.status === "approved" && Number.isInteger(item.approved_release) && (
                      // Reviewed, not yet active: the way to the activation (round 2, no. 10).
                      <>
                        {" "}
                        <a href={`/tasks/releases/${String(item.approved_release)}`} aria-label={text(lang, "library.activateTitle", { title: item.title })}>
                          {text(lang, "library.activate")}
                        </a>
                      </>
                    )}
                  </td>
                  <td>{triggerLabels(lang, item.triggers) || "–"}</td>
                  <td>{lastRun(item)}</td>
                  <td>
                    <Owner lang={lang} item={item} />
                  </td>
                  <td>{folderText(item.folder)}</td>
                  <td className={classes.num}>{runs(item)}</td>
                  <td className={classes.num}>{rate(item)}</td>
                  <td>{menu(item)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

type Kept = Awaited<ReturnType<typeof saveTemplate>>;

/** Why a template was not kept, in the person's words. */
function keptProblem(lang: Language, kept: Kept): string {
  if (kept.code === "FLOW-BUNDLE-PERSONS") {
    return text(lang, "templates.persons");
  }
  if (kept.code === "FLOW-API-CONFLICT") {
    return text(lang, "templates.taken");
  }
  if (kept.code.startsWith("FLOW-ACCESS-")) {
    return text(lang, "templates.notAdmin");
  }
  return kept.problem === "" ? text(lang, "unreachable.text") : kept.problem;
}

function TemplateDialog({
  lang,
  item,
  keep,
  close,
}: {
  readonly lang: Language;
  readonly item: Item;
  readonly keep: (request: { readonly title: string; readonly description: string }) => Promise<Kept>;
  readonly close: (saved: boolean) => void;
}) {
  const [title, setTitle] = useState(item.title === "" ? item.workflow : item.title);
  const [description, setDescription] = useState(item.description);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const start = async (event: FormEvent) => {
    event.preventDefault();
    if (title.trim() === "" || title.length > 120 || title.includes("${") || description.length > 500) {
      setProblem(text(lang, "templates.invalid"));
      return;
    }
    setBusy(true);
    const kept = await keep({ title: title.trim(), description: description.trim() });
    setBusy(false);
    if (kept.ok) {
      close(true);
    } else {
      setProblem(keptProblem(lang, kept));
    }
  };
  return (
    <Dialog labelledBy="template-save-title" onCancel={() => close(false)}>
      <h2 id="template-save-title">{text(lang, "templates.save")}</h2>
      <form onSubmit={(e) => void start(e)} noValidate>
        <p>{text(lang, "templates.saveHelp")}</p>
        <div className={classes.field}>
          <label htmlFor="template-title">{text(lang, "templates.saveTitle")}</label>
          <input id="template-title" value={title} maxLength={120} onChange={(e) => setTitle(e.target.value)} />
        </div>
        <div className={classes.field}>
          <label htmlFor="template-description">{text(lang, "templates.saveDescription")}</label>
          <textarea id="template-description" value={description} maxLength={500} rows={3} onChange={(e) => setDescription(e.target.value)} />
        </div>
        {problem !== "" && (
          <Alert tone="error">
            <Message>{problem}</Message>
          </Alert>
        )}
        <div className={classes.formActions}>
          <button type="submit" className={classes.btn} data-pk-variant="primary" disabled={busy}>
            {text(lang, "templates.save")}
          </button>
          <button type="button" className={classes.btn} data-pk-variant="ghost" onClick={() => close(false)}>
            {text(lang, "editor.cancel")}
          </button>
        </div>
      </form>
    </Dialog>
  );
}

function ImportDialog({ lang, bring, close }: { readonly lang: Language; readonly bring: (file: string) => Promise<Imported>; readonly close: (changed: boolean) => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<Imported | null>(null);
  const start = async (event: FormEvent) => {
    event.preventDefault();
    if (file === null) {
      return;
    }
    if (file.size > BUNDLE_MAX_BYTES) {
      setOutcome({ kind: "refused", code: "too_large" });
      return;
    }
    setBusy(true);
    setOutcome(await bring(await file.text()));
    setBusy(false);
  };
  return (
    <Dialog labelledBy="bundle-import-title" onCancel={() => close(outcome?.kind === "ok")}>
      <h2 id="bundle-import-title">{text(lang, "bundle.import")}</h2>
      {outcome?.kind === "ok" ? (
        <>
          <Alert tone={outcome.ready ? "success" : "warning"}>
            <Message>{text(lang, outcome.ready ? "bundle.importedReady" : "bundle.importedMissing", { version: outcome.version })}</Message>
          </Alert>
          {outcome.untrusted && <p>{text(lang, "bundle.untrusted")}</p>}
          <ul>
            {outcome.drafts.map((d) => (
              <li key={d}>
                <a href={`/workflows/${encodeURIComponent(d)}/edit`}>{d}</a>
              </li>
            ))}
          </ul>
          <button type="button" className={classes.btn} data-pk-variant="primary" onClick={() => close(true)}>
            {text(lang, "bundle.done")}
          </button>
        </>
      ) : (
        <form onSubmit={(e) => void start(e)} noValidate>
          <p>{text(lang, "bundle.importHelp")}</p>
          <div className={classes.field}>
            <label htmlFor="bundle-file">{text(lang, "bundle.file")}</label>
            <input id="bundle-file" type="file" accept=".json,application/json" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          </div>
          {outcome?.kind === "refused" && (
            <Alert tone="error">
              <Message>{text(lang, outcome.code === "FLOW-BUNDLE-UNKNOWN-SIGNER" ? "bundle.unknownSigner" : outcome.code === "too_large" ? "bundle.tooLarge" : "bundle.refused")}</Message>
            </Alert>
          )}
          <div className={classes.formActions}>
            <button type="submit" className={classes.btn} data-pk-variant="primary" disabled={file === null || busy}>
              {text(lang, "bundle.importStart")}
            </button>
            <button type="button" className={classes.btn} data-pk-variant="ghost" onClick={() => close(false)}>
              {text(lang, "editor.cancel")}
            </button>
          </div>
        </form>
      )}
    </Dialog>
  );
}

interface ShareDialogProps {
  readonly lang: Language;
  readonly item: Item;
  readonly close: () => void;
  readonly send: (request: ShareRequest) => Promise<Outcome>;
  readonly list: (workflow: string) => Promise<readonly Share[] | null>;
  readonly revoke: (id: number) => Promise<Outcome>;
  readonly directory?: Directory | undefined;
}

function ShareDialog({ lang, item, close, send, list, revoke, directory: given }: ShareDialogProps) {
  const directory = useRef(given ?? directoryWith()).current;
  const [kind, setKind] = useState<"person" | "group">("person");
  const [subject, setSubject] = useState("");
  const [level, setLevel] = useState<Level>("run");
  const [until, setUntil] = useState("");
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  // null: still reading or not readable; the dialog then shows no list.
  const [existing, setExisting] = useState<readonly Share[] | null>(null);
  const [names, setNames] = useState<ReadonlyMap<string, string>>(new Map());
  const [asking, setAsking] = useState<number | null>(null);
  const [ended, setEnded] = useState<{ readonly tone: "success" | "error"; readonly text: string } | null>(null);
  // A new field after each share: the name shown starts empty again.
  const [round, setRound] = useState(0);

  const load = useCallback(async () => {
    const rows = await list(item.workflow);
    setExisting(rows);
    const persons = (rows ?? []).filter((r) => r.kind === "person").map((r) => r.subject);
    if (persons.length > 0) {
      const found = await directory.names(persons);
      setNames((known) => new Map([...known, ...found.map((f) => [f.id, f.display] as const)]));
    }
  }, [list, item.workflow, directory]);

  useEffect(() => {
    void load();
  }, [load]);

  // The sentence names the person chosen, not their id.
  useEffect(() => {
    let live = true;
    const who = subject.trim();
    if (kind === "person" && who !== "") {
      void directory.names([who]).then((found) => {
        if (live && found.length > 0) {
          setNames((known) => new Map([...known, ...found.map((f) => [f.id, f.display] as const)]));
        }
      });
    }
    return () => {
      live = false;
    };
  }, [subject, kind, directory]);

  const shown = (who: string, as: "person" | "group"): string => (as === "person" ? (names.get(who) ?? who) : who);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const result = await send({ workflow: item.workflow, kind, subject, level, until: until === "" ? null : endOfDay(until) });
    setOutcome(result);
    // One message at a time: what was said about an ended share is over.
    setEnded(null);
    if (result.ok) {
      setSubject("");
      setRound((n) => n + 1);
      await load();
    }
  };
  const end = async (row: Share) => {
    const done = await revoke(row.id);
    setAsking(null);
    // "Geteilt." of a share made before no longer holds once one is ended.
    setOutcome(null);
    setEnded(
      done.ok
        ? { tone: "success", text: text(lang, "share.ended", { name: shown(row.subject, row.kind) }) }
        : { tone: "error", text: done.text === "" ? text(lang, "unreachable.text") : done.text },
    );
    if (done.ok) {
      await load();
    }
  };
  const name = subject.trim() === "" ? "…" : shown(subject.trim(), kind);
  return (
    <Dialog labelledBy="share-title" onCancel={close}>
      <h2 id="share-title">{text(lang, "share.title", { title: item.title })}</h2>
      {existing !== null && existing.length > 0 && (
        <section aria-labelledby="share-existing-title">
          <h3 id="share-existing-title">{text(lang, "share.existing")}</h3>
          <ul>
            {existing.map((row) => (
              <li key={row.id}>
                {text(lang, row.until === null ? "share.row" : Date.parse(row.until) < Date.now() ? "share.rowEnded" : "share.rowUntil", {
                  name: shown(row.subject, row.kind),
                  level: text(lang, `level.${row.level}` as TextKey),
                  until: row.until === null ? "" : new Date(row.until).toLocaleDateString(lang),
                })}{" "}
                {asking === row.id ? (
                  <>
                    <button type="button" className={classes.btn} data-pk-variant="danger" onClick={() => void end(row)}>
                      {text(lang, "share.endSure")}
                    </button>{" "}
                    <button type="button" className={classes.btn} data-pk-variant="ghost" onClick={() => setAsking(null)}>
                      {text(lang, "editor.cancel")}
                    </button>
                  </>
                ) : (
                  <button type="button" className={classes.btn} data-pk-variant="ghost" aria-label={text(lang, "share.endOf", { name: shown(row.subject, row.kind) })} onClick={() => setAsking(row.id)}>
                    {text(lang, "share.end")}
                  </button>
                )}
              </li>
            ))}
          </ul>
        </section>
      )}
      {ended !== null && (
        <Alert tone={ended.tone}>
          <Message>{ended.text}</Message>
        </Alert>
      )}
      <form onSubmit={(e) => void submit(e)}>
        <div className={classes.field}>
          <label htmlFor="share-kind">
            {text(lang, "share.kind")}
          </label>
          <select
            id="share-kind"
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
          <label htmlFor="share-subject">
            {text(lang, "share.subject")}
          </label>
          <PrincipalInput
            key={round}
            id="share-subject"
            lang={lang}
            kind={kind === "person" ? "persons" : "groups"}
            value={subject}
            onChange={setSubject}
            inputProps={{ required: true }}
            directory={directory}
          />
        </div>
        <div className={classes.field}>
          <label htmlFor="share-level">
            {text(lang, "share.level")}
          </label>
          <select id="share-level" value={level} onChange={(e) => setLevel(e.target.value as Level)}>
            {LEVELS.map((l) => (
              <option key={l} value={l}>
                {text(lang, `level.${l}` as TextKey)}
              </option>
            ))}
          </select>
        </div>
        <div className={classes.field}>
          <label htmlFor="share-until">
            {text(lang, "share.until")}
          </label>
          <input id="share-until" type="date" value={until} onChange={(e) => setUntil(e.target.value)} />
        </div>
        <p>{text(lang, "share.sentence", { name, level: text(lang, `verb.${level}` as TextKey) })}</p>
        {outcome !== null && !outcome.ok && (
          <Alert tone="error">
            <Message>{outcome.text === "" ? text(lang, "unreachable.text") : outcome.text}</Message>
          </Alert>
        )}
        {outcome !== null && outcome.ok && (
          <Alert tone="success">
            <Message>{text(lang, "share.done")}</Message>
          </Alert>
        )}
        {outcome !== null && outcome.ok && outcome.nobody === true && (
          <Alert tone="warning">
            <Message>{text(lang, "share.nobody")}</Message>
          </Alert>
        )}
        <div className={classes.dialogActions}>
          <button type="submit" className={classes.btn} data-pk-variant="primary">
            {text(lang, "share.action")}
          </button>
          <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={close}>
            {text(lang, "share.close")}
          </button>
        </div>
      </form>
    </Dialog>
  );
}

// The folders of the library and what a person does with them (ADR 0210):
// the tree of the folders they see, empty ones included, with a menu per
// folder for its owner ("Neuer Unterordner …", "Umbenennen …"), and the
// dialogs that move or copy one workflow into another folder. Renaming
// changes the display name only; the path, which rights, releases and the
// history refer to, stays. flow-api checks every right again.
import { useState, type FormEvent, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { text } from "./i18n";
import { Alert, Dialog, Menu, Message, type MenuItem } from "./kit";
import { FolderPicker } from "./FolderPicker";
import { FOLDER_SEGMENT, folderName, type Folder, type FolderList, type Outcome } from "./folderApi";
import { slug } from "./Start";
import type { Item } from "./libraryApi";

/** One node of the tree: a folder flow-api listed, or one only the listing of workflows names. */
export interface Node {
  readonly path: string;
  readonly name: string;
  readonly depth: number;
  readonly folder: Folder | null;
}

/** The nodes of the tree in path order: the listed folders and the folders of the workflows shown. */
export function treeNodes(list: FolderList | null, shown: readonly string[]): readonly Node[] {
  const nodes = new Map<string, Node>();
  for (const folder of list?.folders ?? []) {
    nodes.set(folder.path, { path: folder.path, name: folderName(folder), depth: folder.depth, folder });
  }
  for (const path of shown) {
    if (!nodes.has(path) && path !== "" && path !== "/") {
      // Known only through a workflow (a share): the path is its name.
      nodes.set(path, { path, name: path, depth: 1, folder: null });
    }
  }
  return [...nodes.values()].sort((a, b) => a.path.localeCompare(b.path));
}

export interface FolderTreeProps {
  readonly lang: Language;
  readonly nodes: readonly Node[];
  readonly chosen: string;
  readonly pick: (path: string) => void;
  /** Create a folder below `parent` ("/" for the top level). */
  readonly createBelow: (parent: string) => void;
  readonly rename: (folder: Folder) => void;
  /** Open who has which role in the folder; absent: the menu does not offer it. */
  readonly access?: ((folder: Folder) => void) | undefined;
  readonly mayCreateTop: boolean;
}

export function FolderTree({ lang, nodes, chosen, pick, createBelow, rename, access, mayCreateTop }: FolderTreeProps): ReactElement {
  const menu = (folder: Folder) => {
    const items: MenuItem[] = [
      { label: text(lang, "folder.newBelow"), onSelect: () => createBelow(folder.path) },
      { label: text(lang, "folder.rename"), onSelect: () => rename(folder) },
    ];
    if (access !== undefined) {
      items.push({ label: text(lang, "folder.access"), onSelect: () => access(folder) });
    }
    return <Menu label={text(lang, "folder.more", { name: folderName(folder) })} items={items} />;
  };
  const current = nodes.find((n) => n.path === chosen)?.folder ?? null;
  return (
    <nav className="flow-folders" aria-label={text(lang, "library.folders")}>
      <ul className="flow-folder-tree">
        <li>
          <button type="button" className={classes.btn} data-pk-variant="ghost" aria-pressed={chosen === ""} onClick={() => pick("")}>
            {text(lang, "library.all")}
          </button>
        </li>
        {nodes.map((node) => (
          <li key={node.path} style={{ paddingInlineStart: `${(node.depth - 1) * 1.25}rem` }}>
            <button
              type="button"
              className={classes.btn}
              data-pk-variant="ghost"
              aria-pressed={chosen === node.path}
              title={node.path}
              onClick={() => pick(node.path)}
            >
              {node.name}
            </button>
            {node.folder?.may_manage === true && menu(node.folder)}
          </li>
        ))}
      </ul>
      <p>
        {current?.may_create === true && (
          <a className={classes.btn} data-pk-variant="secondary" href={`/workflows/new?folder=${encodeURIComponent(current.path)}`}>
            {text(lang, "folder.newWorkflowHere")}
          </a>
        )}
        {mayCreateTop && (
          <button type="button" className={classes.btn} data-pk-variant="ghost" onClick={() => createBelow("/")}>
            {text(lang, "folder.newTop")}
          </button>
        )}
      </p>
    </nav>
  );
}

function problemText(lang: Language, outcome: Outcome): string {
  if (outcome.ok) {
    return "";
  }
  return outcome.text === "" ? text(lang, "unreachable.text") : outcome.text;
}

function Actions({ lang, label, busy, close }: { readonly lang: Language; readonly label: string; readonly busy: boolean; readonly close: () => void }) {
  return (
    <div className={classes.dialogActions}>
      <button type="submit" className={classes.btn} data-pk-variant="primary" disabled={busy}>
        {label}
      </button>
      <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={close}>
        {text(lang, "editor.cancel")}
      </button>
    </div>
  );
}

/** "Neuer Ordner" or "Neuer Unterordner": the short name (the last segment) and a display name. */
export function NewFolderDialog({
  lang,
  parent,
  create,
  close,
}: {
  readonly lang: Language;
  readonly parent: string;
  readonly create: (path: string, title: string) => Promise<Outcome>;
  readonly close: (created: string | null) => void;
}): ReactElement {
  const [title, setTitle] = useState("");
  const [segment, setSegment] = useState("");
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const path = (parent === "/" ? "" : parent) + "/" + segment;
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!FOLDER_SEGMENT.test(segment) || title.length > 80) {
      setProblem(text(lang, "folder.problem.segment"));
      return;
    }
    setBusy(true);
    const done = await create(path, title);
    setBusy(false);
    if (done.ok) {
      close(path);
    } else {
      setProblem(problemText(lang, done));
    }
  };
  return (
    <Dialog labelledBy="folder-new-title" onCancel={() => close(null)}>
      <h2 id="folder-new-title">{text(lang, parent === "/" ? "folder.newTop" : "folder.newBelow")}</h2>
      <form onSubmit={(e) => void submit(e)} noValidate>
        {parent !== "/" && <p>{text(lang, "folder.below", { path: parent })}</p>}
        <div className={classes.field}>
          <label htmlFor="folder-new-name">{text(lang, "folder.title")}</label>
          <input
            id="folder-new-name"
            maxLength={80}
            value={title}
            onChange={(e) => {
              setTitle(e.target.value);
              setSegment(slug(e.target.value));
            }}
          />
        </div>
        <div className={classes.field}>
          <label htmlFor="folder-new-segment">{text(lang, "folder.segment")}</label>
          <p id="folder-new-segment-help">{text(lang, "folder.segmentHelp", { path })}</p>
          <input id="folder-new-segment" aria-describedby="folder-new-segment-help" maxLength={63} value={segment} onChange={(e) => setSegment(e.target.value)} />
        </div>
        {problem !== "" && (
          <Alert tone="error">
            <Message>{problem}</Message>
          </Alert>
        )}
        <Actions lang={lang} label={text(lang, "folder.create")} busy={busy} close={() => close(null)} />
      </form>
    </Dialog>
  );
}

/** "Umbenennen": the display name only; the path and everything bound to it stay. */
export function RenameFolderDialog({
  lang,
  folder,
  rename,
  close,
}: {
  readonly lang: Language;
  readonly folder: Folder;
  readonly rename: (title: string) => Promise<Outcome>;
  readonly close: (renamed: boolean) => void;
}): ReactElement {
  const [title, setTitle] = useState(folder.title ?? "");
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (title.length > 80) {
      setProblem(text(lang, "folder.problem.title"));
      return;
    }
    setBusy(true);
    const done = await rename(title);
    setBusy(false);
    if (done.ok) {
      close(true);
    } else {
      setProblem(problemText(lang, done));
    }
  };
  return (
    <Dialog labelledBy="folder-rename-title" onCancel={() => close(false)}>
      <h2 id="folder-rename-title">{text(lang, "folder.renameTitle", { name: folderName(folder) })}</h2>
      <form onSubmit={(e) => void submit(e)} noValidate>
        <p>{text(lang, "folder.renameHelp", { path: folder.path })}</p>
        <div className={classes.field}>
          <label htmlFor="folder-rename-name">{text(lang, "folder.title")}</label>
          <input id="folder-rename-name" maxLength={80} value={title} onChange={(e) => setTitle(e.target.value)} />
        </div>
        {problem !== "" && (
          <Alert tone="error">
            <Message>{problem}</Message>
          </Alert>
        )}
        <Actions lang={lang} label={text(lang, "folder.renameSave")} busy={busy} close={() => close(false)} />
      </form>
    </Dialog>
  );
}

/** "In Ordner verschieben": the move makes a draft in the new folder (ADR 0156, point 8). */
export function MoveDialog({
  lang,
  item,
  move,
  close,
  load,
}: {
  readonly lang: Language;
  readonly item: Item;
  readonly move: (folder: string) => Promise<Outcome>;
  readonly close: (moved: string | null) => void;
  readonly load?: () => Promise<FolderList | null>;
}): ReactElement {
  const [folder, setFolder] = useState("");
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (folder === "") {
      setProblem(text(lang, "start.problem.folder"));
      return;
    }
    setBusy(true);
    const done = await move(folder);
    setBusy(false);
    if (done.ok) {
      close(folder);
    } else {
      setProblem(problemText(lang, done));
    }
  };
  return (
    <Dialog labelledBy="move-title" onCancel={() => close(null)}>
      <h2 id="move-title">{text(lang, "move.title", { title: item.title === "" ? item.workflow : item.title })}</h2>
      <form onSubmit={(e) => void submit(e)} noValidate>
        <p>{text(lang, "move.from", { path: item.folder })}</p>
        <FolderPicker lang={lang} id="move-folder" value={folder} onChange={setFolder} exclude={item.folder} load={load} />
        {item.has_active === true ? (
          <Alert tone="warning">
            <Message>{text(lang, "move.activeStays")}</Message>
          </Alert>
        ) : (
          <p>{text(lang, "move.draft")}</p>
        )}
        {item.status === "in_review" && <p>{text(lang, "move.submitted")}</p>}
        {problem !== "" && (
          <Alert tone="error">
            <Message>{problem}</Message>
          </Alert>
        )}
        <Actions lang={lang} label={text(lang, "move.action")} busy={busy} close={() => close(null)} />
      </form>
    </Dialog>
  );
}

/** "Kopieren": a new workflow under a new short name, as a draft in the chosen folder. */
export function CopyDialog({
  lang,
  item,
  copy,
  close,
  load,
}: {
  readonly lang: Language;
  readonly item: Item;
  readonly copy: (name: string, folder: string) => Promise<Outcome>;
  readonly close: (copied: string | null) => void;
  readonly load?: () => Promise<FolderList | null>;
}): ReactElement {
  const [name, setName] = useState(`${item.workflow}-kopie`.slice(0, 63).replace(/-+$/, ""));
  const [folder, setFolder] = useState("");
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!FOLDER_SEGMENT.test(name) || name === item.workflow) {
      setProblem(text(lang, "start.problem.name"));
      return;
    }
    if (folder === "") {
      setProblem(text(lang, "start.problem.folder"));
      return;
    }
    setBusy(true);
    const done = await copy(name, folder);
    setBusy(false);
    if (done.ok) {
      close(name);
    } else {
      setProblem(done.code === "FLOW-CLONE-NAME-TAKEN" ? text(lang, "copy.taken") : problemText(lang, done));
    }
  };
  return (
    <Dialog labelledBy="copy-title" onCancel={() => close(null)}>
      <h2 id="copy-title">{text(lang, "copy.title", { title: item.title === "" ? item.workflow : item.title })}</h2>
      <form onSubmit={(e) => void submit(e)} noValidate>
        <p>{text(lang, "copy.help")}</p>
        <div className={classes.field}>
          <label htmlFor="copy-name">{text(lang, "start.nameField")}</label>
          <input id="copy-name" maxLength={63} value={name} onChange={(e) => setName(e.target.value)} />
        </div>
        <FolderPicker lang={lang} id="copy-folder" value={folder} onChange={setFolder} query={item.folder} load={load} />
        {problem !== "" && (
          <Alert tone="error">
            <Message>{problem}</Message>
          </Alert>
        )}
        <Actions lang={lang} label={text(lang, "copy.action")} busy={busy} close={() => close(null)} />
      </form>
    </Dialog>
  );
}

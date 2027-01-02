// The choice of the folder of a workflow (ADR 0210): a list of the folders the
// person may create workflows in, with the display name and the path, one
// always chosen ahead (see preselect in folderApi). One component for the new
// workflow, the guided start, the start from a template and the copy of a
// workflow; flow-api checks the folder and the right again on saving.
import { useCallback, useEffect, useLayoutEffect, useState, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { text } from "./i18n";
import { Alert, HelpLabel, Message } from "./kit";
import { folderName, lastFolder, preselect, readFolders, type Folder, type FolderList } from "./folderApi";

export interface FolderPickerProps {
  readonly lang: Language;
  readonly id?: string;
  /** The chosen path ("/sales/eu"); "" while nothing is chosen. */
  readonly value: string;
  readonly onChange: (path: string) => void;
  /** `?folder=` of the address: the folder the library showed. */
  readonly query?: string | null;
  /** A folder not to offer, e.g. the one a workflow is moved out of. */
  readonly exclude?: string;
  readonly load?: (() => Promise<FolderList | null>) | undefined;
  readonly last?: () => string | null;
  /** Given, the field offers "Neuer Unterordner …" and "Neuer Ordner …"
   *  right there; the page asks for the new folder (parent "/" for a top
   *  folder) and mounts the picker again with a new key once it is made. */
  readonly newFolder?: (parent: string) => void;
}

const LOAD = () => readFolders("create");

/** The label of one entry: indented by depth, the name, then the path and the marks. */
export function entryLabel(lang: Language, folder: Folder, defaultFolder: string | null): string {
  const indent = "  ".repeat(Math.max(0, folder.depth - 1));
  const marks = [folder.private ? text(lang, "folder.private") : text(lang, "folder.shared")];
  if (folder.path === defaultFolder) {
    marks.push(text(lang, "folder.default"));
  }
  return `${indent}${folderName(folder)} · ${folder.path} (${marks.join(", ")})`;
}

export function FolderPicker({ lang, id = "folder-picker", value, onChange, query = null, exclude, load = LOAD, last = lastFolder, newFolder }: FolderPickerProps): ReactElement {
  const [list, setList] = useState<FolderList | null | undefined>(undefined);
  const fetchList = useCallback(() => {
    setList(undefined);
    void load().then(setList);
  }, [load]);
  useEffect(fetchList, [fetchList]);
  const offered = list ? list.folders.filter((f) => f.may_create && f.path !== exclude) : [];
  const mayTop = newFolder !== undefined && list != null && list.may_create_top;
  const topButton = mayTop && (
    <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={() => newFolder("/")}>
      {text(lang, "folder.newTop")}
    </button>
  );
  const chosen = offered.some((f) => f.path === value);
  const ahead = list ? preselect(offered, { query, defaultFolder: list.default_folder, lastUsed: last() }) : null;
  useLayoutEffect(() => {
    // A folder is always chosen once there is one: the rule of preselect. Before
    // the list is shown, so that it never overwrites a choice of the person.
    if (list && !chosen && ahead !== null && ahead !== value) {
      onChange(ahead);
    }
  }, [list, chosen, ahead, value, onChange]);

  if (list === undefined) {
    return <p role="status">{text(lang, "folder.loading")}</p>;
  }
  if (list === null) {
    return (
      <Alert tone="error">
        <Message>{text(lang, "folder.unreachable")}</Message>
        <button type="button" className={classes.btn} onClick={fetchList}>
          {text(lang, "unreachable.retry")}
        </button>
      </Alert>
    );
  }
  if (offered.length === 0) {
    return (
      <>
        <Alert tone="warning">
          <Message>{text(lang, list.may_create_top ? (mayTop ? "folder.noneYetHere" : "folder.noneYet") : "folder.noneAllowed")}</Message>
        </Alert>
        {mayTop && <div className={classes.cluster}>{topButton}</div>}
      </>
    );
  }
  return (
    <div className={classes.field}>
      <HelpLabel lang={lang} htmlFor={id} label={text(lang, "start.folderField")} help={<p>{text(lang, "folder.help")}</p>} />
      <select id={id} aria-describedby={`${id}-help`} value={chosen ? value : ""} onChange={(e) => onChange(e.target.value)}>
        {!chosen && <option value="">{text(lang, "start.choose")}</option>}
        {offered.map((f) => (
          <option key={f.path} value={f.path}>
            {entryLabel(lang, f, list.default_folder)}
          </option>
        ))}
      </select>
      {newFolder !== undefined && (
        <div className={classes.cluster}>
          {chosen && (
            <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={() => newFolder(value)}>
              {text(lang, "folder.newBelowOf", { name: folderName(offered.find((f) => f.path === value) ?? { path: value, title: null }) })}
            </button>
          )}
          {topButton}
        </div>
      )}
    </div>
  );
}

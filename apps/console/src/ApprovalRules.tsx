// "Freigabe von Versionen" on the page "Einstellungen" (ADR 0218): what each
// level needs before a version goes live, and who approves it. flow-api lets
// only flow-admin change the rules; the card shows them to whoever may read
// them and stays away otherwise.
import { useEffect, useRef, useState, type FormEvent } from "react";
import { classes, type Language } from "@papaia/kit";
import type { Fetch } from "./api";
import {
  approvalRules,
  ROLES,
  saveApprovalRules,
  type Alternative,
  type AlternativeKind,
  type Entry,
  type Level,
  type Mode,
  type RuleRow,
  type Rules,
  type RulesLoaded,
  type Saved,
} from "./approvalRulesApi";
import type { Directory } from "./directoryApi";
import { text, type TextKey } from "./i18n";
import { Alert, Card, Dialog, Dl, Message } from "./kit";
import { PrincipalInput } from "./PrincipalInput";

const MAX_ALTERNATIVES = 20;

export interface ApprovalRulesProps {
  readonly lang: Language;
  /** The session's CSRF token; without it the card only shows. */
  readonly csrf?: string | undefined;
  readonly fetcher?: Fetch | undefined;
  readonly read?: (lang: Language, fetcher?: Fetch) => Promise<RulesLoaded>;
  readonly save?: (rows: readonly RuleRow[], csrf: string, lang: Language, fetcher?: Fetch) => Promise<Saved>;
  readonly directory?: Directory | undefined;
}

function named(lang: Language, a: Alternative): string {
  return a.kind === "role" ? text(lang, `rules.role.${a.id}` as TextKey) : a.label;
}

/** One level in a sentence: whether it is approved, and by whom. */
export function summary(lang: Language, row: RuleRow): string {
  if (row.mode === "none") {
    return text(lang, "rules.mode.none");
  }
  if (row.entries.length === 0) {
    return text(lang, row.twoPersons ? "rules.who.fixedTwo" : "rules.who.reviewers");
  }
  const parts = row.entries.map((e) => e.map((a) => named(lang, a)).join(text(lang, "rules.or")));
  return text(lang, "rules.who.named", { who: parts.join(text(lang, "rules.and")) });
}

export function ApprovalRulesCard({ lang, csrf, fetcher, read = approvalRules, save = saveApprovalRules, directory }: ApprovalRulesProps) {
  const [rules, setRules] = useState<Rules | null>(null);
  const [editing, setEditing] = useState(false);
  useEffect(() => {
    let live = true;
    void read(lang, fetcher).then((got) => {
      if (live && got.kind === "ok") {
        setRules(got.value);
      }
    });
    return () => {
      live = false;
    };
  }, [lang, fetcher, read]);
  if (rules === null) {
    return null;
  }
  return (
    <Card
      title={text(lang, "rules.title")}
      id="settings-version-approvals"
      foot={text(lang, "rules.foot")}
      action={
        csrf !== undefined && csrf !== "" ? (
          <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={() => setEditing(true)}>
            {text(lang, "rules.change")}
          </button>
        ) : undefined
      }
    >
      <Dl items={rules.rows.map((row) => [text(lang, `rules.level.${row.level}` as TextKey), summary(lang, row)] as const)} />
      {rules.rows
        .filter((row) => row.mode === "before_use")
        .flatMap((row) =>
          row.nobody.map((position) => (
            <Alert key={`${row.level}:${position}`} tone="warning">
              <Message>
                {text(lang, row.entries.length > 1 ? "rules.nobody.nth" : "rules.nobody", {
                  level: text(lang, `rules.level.${row.level}` as TextKey),
                  position: String(position),
                })}
              </Message>
            </Alert>
          )),
        )}
      {editing && csrf !== undefined && (
        <RulesDialog
          lang={lang}
          rows={rules.rows}
          directory={directory}
          close={() => setEditing(false)}
          send={(rows) => save(rows, csrf, lang, fetcher)}
          done={(value) => {
            setRules(value);
            setEditing(false);
          }}
        />
      )}
    </Card>
  );
}

interface RulesDialogProps {
  readonly lang: Language;
  readonly rows: readonly RuleRow[];
  readonly directory?: Directory | undefined;
  readonly close: () => void;
  readonly send: (rows: readonly RuleRow[]) => Promise<Saved>;
  readonly done: (value: Rules) => void;
}

function RulesDialog({ lang, rows, directory, close, send, done }: RulesDialogProps) {
  const [draft, setDraft] = useState<readonly RuleRow[]>(rows);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const change = (level: Level, next: Partial<RuleRow>) => setDraft((now) => now.map((r) => (r.level === level ? { ...r, ...next } : r)));
  // What is typed into an entry but not yet added: saving takes it along,
  // so nothing a person entered is dropped without a word.
  const typed = useRef(new Map<string, Entry[number]>());
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setFailed(null);
    const complete = draft.map((row) =>
      row.mode !== "before_use"
        ? row
        : {
            ...row,
            entries: row.entries.map((entry, index) => {
              const more = typed.current.get(`${row.level}:${String(index)}`);
              return more === undefined ? entry : [...entry, more];
            }),
          },
    );
    const answer = await send(complete);
    setBusy(false);
    if (answer.ok) {
      done(answer.value);
    } else {
      setFailed(answer.text || text(lang, "rules.failed"));
    }
  };
  return (
    <Dialog labelledBy="rules-dialog-title" onCancel={close} testId="rules-dialog">
      <h2 id="rules-dialog-title">{text(lang, "rules.title")}</h2>
      <p>{text(lang, "rules.intro")}</p>
      <form onSubmit={(e) => void submit(e)} noValidate>
        {draft
          .filter((row) => row.entriesAllowed)
          .map((row) => (
            <LevelEditor
              key={row.level}
              lang={lang}
              row={row}
              directory={directory}
              change={(next) => change(row.level, next)}
              typed={(index, more) => {
                const key = `${row.level}:${String(index)}`;
                if (more === null) {
                  typed.current.delete(key);
                } else {
                  typed.current.set(key, more);
                }
              }}
            />
          ))}
        {failed !== null && (
          <Alert tone="error">
            <Message>{failed}</Message>
          </Alert>
        )}
        <div className={classes.dialogActions}>
          <button type="submit" className={classes.btn} data-pk-variant="primary" disabled={busy}>
            {text(lang, "rules.save")}
          </button>
          <button type="button" className={classes.btn} data-pk-variant="secondary" onClick={close}>
            {text(lang, "rules.cancel")}
          </button>
        </div>
      </form>
    </Dialog>
  );
}

interface LevelEditorProps {
  readonly lang: Language;
  readonly row: RuleRow;
  readonly directory?: Directory | undefined;
  readonly change: (next: Partial<RuleRow>) => void;
  /** What entry `index` holds typed but not added; null when nothing. */
  readonly typed?: ((index: number, more: Entry[number] | null) => void) | undefined;
}

function LevelEditor({ lang, row, directory, change, typed }: LevelEditorProps) {
  const id = `rules-${row.level}`;
  const who = row.entries.length === 0 ? "reviewers" : row.entries.length === 1 ? "one" : "two";
  const setWho = (value: string) => {
    const first = row.entries[0] ?? [];
    change({ entries: value === "reviewers" ? [] : value === "one" ? [first] : [first, row.entries[1] ?? []] });
  };
  const setEntry = (index: number, entry: Entry) => change({ entries: row.entries.map((e, i) => (i === index ? entry : e)) });
  return (
    <fieldset>
      <legend>{text(lang, `rules.level.${row.level}` as TextKey)}</legend>
      {row.choices.length > 1 && (
        <div className={classes.field}>
          <label htmlFor={`${id}-mode`}>{text(lang, "rules.mode")}</label>
          <select id={`${id}-mode`} value={row.mode} onChange={(e) => change({ mode: e.target.value as Mode })}>
            {row.choices.map((mode) => (
              <option key={mode} value={mode}>
                {text(lang, `rules.mode.${mode}` as TextKey)}
              </option>
            ))}
          </select>
          {row.mode === "none" && <p>{text(lang, "rules.mode.noneHelp")}</p>}
        </div>
      )}
      {row.mode === "before_use" && (
        <>
          <div className={classes.field}>
            <label htmlFor={`${id}-who`}>{text(lang, "rules.who")}</label>
            <select id={`${id}-who`} value={who} onChange={(e) => setWho(e.target.value)}>
              <option value="reviewers">{text(lang, "rules.who.reviewers")}</option>
              <option value="one">{text(lang, "rules.who.one")}</option>
              <option value="two">{text(lang, "rules.who.two")}</option>
            </select>
          </div>
          {row.entries.map((entry, index) => (
            <EntryEditor
              key={index}
              id={`${id}-entry-${index + 1}`}
              lang={lang}
              title={text(lang, row.entries.length === 1 ? "rules.entry.only" : index === 0 ? "rules.entry.first" : "rules.entry.second")}
              entry={entry}
              directory={directory}
              change={(next) => setEntry(index, next)}
              typed={(more) => typed?.(index, more)}
            />
          ))}
        </>
      )}
    </fieldset>
  );
}

interface EntryEditorProps {
  readonly id: string;
  readonly lang: Language;
  readonly title: string;
  readonly entry: Entry;
  readonly directory?: Directory | undefined;
  readonly change: (entry: Entry) => void;
  readonly typed?: ((more: Entry[number] | null) => void) | undefined;
}

function EntryEditor({ id, lang, title, entry, directory, change, typed }: EntryEditorProps) {
  const [kind, setKind] = useState<AlternativeKind>("person");
  const [value, setValue] = useState("");
  const [round, setRound] = useState(0);
  const chosen = kind === "role" ? value || ROLES[0] : value.trim();
  const known = entry.some((a) => a.kind === kind && a.id === chosen);
  const full = entry.length >= MAX_ALTERNATIVES;
  // A name typed and not added goes along when the dialog is saved; a role
  // always shows one, so only a typed person or group counts.
  const pending = kind !== "role" && chosen !== "" && !known && !full ? chosen : "";
  useEffect(() => {
    typed?.(pending === "" ? null : { kind, id: pending, label: pending });
    return () => typed?.(null);
    // The callback is new on every render and no reason to report again.
  }, [kind, pending]);
  const add = () => {
    if (chosen === "" || known || full) {
      return;
    }
    change([...entry, { kind, id: chosen, label: chosen }]);
    setValue("");
    setRound((n) => n + 1);
  };
  return (
    <div role="group" aria-labelledby={`${id}-title`}>
      <h3 id={`${id}-title`}>{title}</h3>
      {entry.length === 0 ? (
        <p>{text(lang, "rules.entry.empty")}</p>
      ) : (
        <ul>
          {entry.map((a) => (
            <li key={`${a.kind}:${a.id}`}>
              {text(lang, `rules.kind.${a.kind}` as TextKey)}: {named(lang, a)}{" "}
              <button
                type="button"
                className={classes.btn}
                data-pk-variant="ghost"
                aria-label={text(lang, "rules.removeOf", { name: named(lang, a) })}
                onClick={() => change(entry.filter((x) => x !== a))}
              >
                {text(lang, "rules.remove")}
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className={classes.field}>
        <label htmlFor={`${id}-kind`}>{text(lang, "rules.kind")}</label>
        <select
          id={`${id}-kind`}
          value={kind}
          onChange={(e) => {
            setKind(e.target.value as AlternativeKind);
            setValue("");
            setRound((n) => n + 1);
          }}
        >
          <option value="person">{text(lang, "rules.kind.person")}</option>
          <option value="group">{text(lang, "rules.kind.group")}</option>
          <option value="role">{text(lang, "rules.kind.role")}</option>
        </select>
      </div>
      <div className={classes.field}>
        <label htmlFor={`${id}-value`}>{text(lang, `rules.kind.${kind}` as TextKey)}</label>
        {kind === "role" ? (
          <select id={`${id}-value`} value={chosen} onChange={(e) => setValue(e.target.value)}>
            {ROLES.map((role) => (
              <option key={role} value={role}>
                {text(lang, `rules.role.${role}` as TextKey)}
              </option>
            ))}
          </select>
        ) : (
          <PrincipalInput key={round} id={`${id}-value`} lang={lang} kind={kind === "person" ? "persons" : "groups"} value={value} onChange={setValue} directory={directory} />
        )}
      </div>
      <button type="button" className={classes.btn} data-pk-variant="secondary" disabled={chosen === "" || known || full} onClick={add}>
        {text(lang, "rules.add")}
      </button>
    </div>
  );
}

// "Weitere Einstellungen › Ablauf": the settings of the whole workflow that
// the engine reads (definition schema, `spec`): the workflow that handles a
// failed run (ADR 0116), the time limit of a run, how many runs may go at
// once with what happens to one more, and the notes of a run (ADR 0187). A
// setting left empty is removed.

import { useState, type FormEvent, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { text } from "../i18n";
import type { Workflow } from "./Editor";
import type { Definition } from "./structure";
import { IconPicker } from "../IconPicker";
import { DEFAULT_ICON, iconOf, type WorkflowIcon } from "../workflowIcons";

const UNITS = ["m", "h", "d", "bd"] as const;
type Unit = (typeof UNITS)[number];
const DURATION = /^([1-9][0-9]*)(ms|s|m|h|d|bh|bd)$/;
const CONFLICTS = ["queue", "reject", "cancel_oldest"] as const;
type Conflict = (typeof CONFLICTS)[number];

interface Draft {
  readonly handler: string;
  readonly channel: string;
  readonly amount: string;
  readonly unit: Unit;
  readonly max: string;
  readonly key: string;
  readonly conflict: Conflict;
  readonly tags: string;
  readonly saved: string;
  /** The notes of a run, one `name = template` per line (ADR 0187). */
  readonly notes: string;
  /** The symbol in the library (metadata.icon); the default is not stored. */
  readonly icon: WorkflowIcon;
}

const NOTE_NAME = /^[a-z][a-z0-9_-]{0,62}$/;
const NOTES_MAX = 10;

/** The notes of the draft by name, or null when a line is not `name = template`. */
export function notesOf(raw: string): Record<string, string> | null {
  const out: Record<string, string> = {};
  for (const line of raw.split("\n")) {
    if (line.trim() === "") {
      continue;
    }
    const at = line.indexOf("=");
    const name = at < 0 ? "" : line.slice(0, at).trim();
    const template = line.slice(at + 1).trim();
    if (!NOTE_NAME.test(name) || name in out || template === "" || template.length > 1000) {
      return null;
    }
    out[name] = template;
  }
  return Object.keys(out).length > NOTES_MAX ? null : out;
}

function notesText(notes: unknown): string {
  if (!isRecord(notes)) {
    return "";
  }
  return Object.entries(notes)
    .filter((entry): entry is [string, string] => typeof entry[1] === "string")
    .map(([name, template]) => `${name} = ${template}`)
    .join("\n");
}

/** The tags of the draft as labels: "key" without a value, "key: value" with one. */
export function labelsOf(tags: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const raw of tags.split(",").slice(0, 20)) {
    const [key = "", ...rest] = raw.split(":");
    const name = key.trim().slice(0, 100);
    if (name !== "") {
      out[name] = rest.join(":").trim().slice(0, 100);
    }
  }
  return out;
}

function tagsOf(labels: unknown): string {
  if (!isRecord(labels)) {
    return "";
  }
  return Object.entries(labels)
    .filter((entry): entry is [string, string] => typeof entry[1] === "string")
    .map(([key, value]) => (value === "" || value === "true" ? key : `${key}: ${value}`))
    .join(", ");
}

function isRecord(value: unknown): value is Readonly<Record<string, unknown>> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/** The draft of the settings from the definition. */
export function settingsDraft(definition: Definition): Draft {
  const spec = isRecord(definition.spec) ? definition.spec : {};
  const failure = isRecord(spec.on_failure) ? spec.on_failure : {};
  const concurrency = isRecord(spec.concurrency) ? spec.concurrency : {};
  const found = typeof spec.timeout === "string" ? DURATION.exec(spec.timeout) : null;
  const unit = (UNITS as readonly string[]).includes(found?.[2] ?? "") ? (found?.[2] as Unit) : "h";
  return {
    handler: typeof failure.workflow === "string" ? failure.workflow : "",
    channel: typeof failure.channel === "string" ? failure.channel : "",
    amount: found !== null && unit === found[2] ? (found[1] ?? "") : "",
    unit,
    max: typeof concurrency.max === "number" ? String(concurrency.max) : "",
    key: typeof concurrency.key === "string" ? concurrency.key : "",
    conflict: (CONFLICTS as readonly unknown[]).includes(concurrency.on_conflict) ? (concurrency.on_conflict as Conflict) : "queue",
    tags: tagsOf(isRecord(definition.metadata) ? definition.metadata.labels : undefined),
    saved: isRecord(spec.ui) && typeof spec.ui.minutes_saved === "number" ? String(spec.ui.minutes_saved) : "",
    notes: notesText(spec.notes),
    icon: iconOf(isRecord(definition.metadata) ? definition.metadata.icon : undefined),
  };
}

/** The problems of the draft by field; empty when it can be applied. */
export function settingsProblems(draft: Draft): Record<string, "settings.wholeNumber" | "settings.notesInvalid"> {
  const out: Record<string, "settings.wholeNumber" | "settings.notesInvalid"> = {};
  if (notesOf(draft.notes) === null) {
    out.notes = "settings.notesInvalid";
  }
  if (draft.amount.trim() !== "" && !/^[1-9][0-9]{0,5}$/.test(draft.amount.trim())) {
    out.amount = "settings.wholeNumber";
  }
  if (draft.max.trim() !== "" && !/^[1-9][0-9]{0,4}$/.test(draft.max.trim())) {
    out.max = "settings.wholeNumber";
  }
  if (draft.saved.trim() !== "" && !(/^[1-9][0-9]{0,3}$/.test(draft.saved.trim()) && Number(draft.saved.trim()) <= 10000)) {
    out.saved = "settings.wholeNumber";
  }
  return out;
}

/** The definition with the settings of the draft; empty settings are removed. */
export function withSettings(definition: Definition, draft: Draft): Definition {
  const spec: Record<string, unknown> = { ...(isRecord(definition.spec) ? definition.spec : {}) };
  delete spec.on_failure;
  delete spec.timeout;
  delete spec.concurrency;
  delete spec.notes;
  const notes = notesOf(draft.notes);
  if (notes !== null && Object.keys(notes).length > 0) {
    spec.notes = notes;
  }
  if (draft.handler !== "") {
    spec.on_failure = { workflow: draft.handler, ...(draft.channel.trim() === "" ? {} : { channel: draft.channel.trim() }) };
  }
  if (draft.amount.trim() !== "") {
    spec.timeout = `${draft.amount.trim()}${draft.unit}`;
  }
  if (draft.max.trim() !== "") {
    // Without a key all runs of the workflow count together.
    spec.concurrency = { key: draft.key.trim() === "" ? "all" : draft.key.trim(), max: Number(draft.max.trim()), on_conflict: draft.conflict };
  }
  // Outside the behaviour: the minutes one successful run saves, for the figures.
  const ui: Record<string, unknown> = { ...(isRecord(spec.ui) ? spec.ui : {}) };
  if (draft.saved.trim() === "") {
    delete ui.minutes_saved;
  } else {
    ui.minutes_saved = Number(draft.saved.trim());
  }
  if (Object.keys(ui).length === 0) {
    delete spec.ui;
  } else {
    spec.ui = ui;
  }
  const metadata: Record<string, unknown> = { ...(isRecord(definition.metadata) ? definition.metadata : {}) };
  const labels = labelsOf(draft.tags);
  if (Object.keys(labels).length === 0) {
    delete metadata.labels;
  } else {
    metadata.labels = labels;
  }
  if (draft.icon === DEFAULT_ICON) {
    delete metadata.icon;
  } else {
    metadata.icon = draft.icon;
  }
  return { ...definition, metadata, spec };
}

export function WorkflowSettings(props: {
  readonly lang: Language;
  readonly definition: Definition;
  readonly workflows: readonly Workflow[];
  readonly readOnly: boolean;
  readonly onApply: (next: Definition) => void;
}): ReactElement {
  const { lang, definition } = props;
  const [draft, setDraft] = useState(() => settingsDraft(definition));
  const [checked, setChecked] = useState(false);
  const set = (change: Partial<Draft>) => setDraft((old) => ({ ...old, ...change }));
  const own = isRecord(definition.metadata) ? definition.metadata.name : undefined;
  const handlers = props.workflows.filter((w) => w.workflow !== own);
  const problems = checked ? settingsProblems(draft) : {};
  const apply = (event: FormEvent) => {
    event.preventDefault();
    setChecked(true);
    if (Object.keys(settingsProblems(draft)).length === 0) {
      props.onApply(withSettings(definition, draft));
    }
  };
  return (
    <form className="flow-settings" aria-label={text(lang, "settings.title")} onSubmit={apply} noValidate>
      <fieldset disabled={props.readOnly}>
        <legend>{text(lang, "settings.title")}</legend>
        <div className={classes.field}>
          <label htmlFor="flow-settings-handler">{text(lang, "settings.handler")}</label>
          <select id="flow-settings-handler" aria-describedby="flow-settings-handler-help" value={draft.handler} onChange={(e) => set({ handler: e.target.value })}>
            <option value="">{text(lang, "settings.handlerNone")}</option>
            {handlers.map((w) => (
              <option key={w.workflow} value={w.workflow}>
                {w.title}
              </option>
            ))}
            {draft.handler !== "" && !handlers.some((w) => w.workflow === draft.handler) && <option value={draft.handler}>{draft.handler}</option>}
          </select>
          <p id="flow-settings-handler-help">{text(lang, "settings.handlerHelp")}</p>
        </div>
        {draft.handler !== "" && (
          <div className={classes.field}>
            <label htmlFor="flow-settings-channel">{text(lang, "settings.channel")}</label>
            <input id="flow-settings-channel" type="text" maxLength={100} value={draft.channel} onChange={(e) => set({ channel: e.target.value })} />
          </div>
        )}
        <div className={classes.field}>
          <label htmlFor="flow-settings-timeout">{text(lang, "settings.timeout")}</label>
          <div className="flow-expert-duration">
            <input
              id="flow-settings-timeout"
              type="text"
              inputMode="numeric"
              maxLength={6}
              aria-describedby="flow-settings-timeout-help"
              aria-invalid={problems.amount === undefined ? undefined : true}
              value={draft.amount}
              onChange={(e) => set({ amount: e.target.value })}
            />
            <select aria-label={text(lang, "expert.unit", { field: text(lang, "settings.timeout") })} value={draft.unit} onChange={(e) => set({ unit: e.target.value as Unit })}>
              {UNITS.map((u) => (
                <option key={u} value={u}>
                  {text(lang, `expert.unit.${u}`)}
                </option>
              ))}
            </select>
          </div>
          <p id="flow-settings-timeout-help">{text(lang, "settings.timeoutHelp")}</p>
          {problems.amount !== undefined && <p className={classes.fieldError}>{text(lang, problems.amount)}</p>}
        </div>
        <div className={classes.field}>
          <label htmlFor="flow-settings-max">{text(lang, "settings.max")}</label>
          <input
            id="flow-settings-max"
            type="text"
            inputMode="numeric"
            maxLength={5}
            aria-describedby="flow-settings-max-help"
            aria-invalid={problems.max === undefined ? undefined : true}
            value={draft.max}
            onChange={(e) => set({ max: e.target.value })}
          />
          <p id="flow-settings-max-help">{text(lang, "settings.maxHelp")}</p>
          {problems.max !== undefined && <p className={classes.fieldError}>{text(lang, problems.max)}</p>}
        </div>
        {draft.max.trim() !== "" && (
          <>
            <div className={classes.field}>
              <label htmlFor="flow-settings-key">{text(lang, "settings.key")}</label>
              <input id="flow-settings-key" type="text" maxLength={500} aria-describedby="flow-settings-key-help" value={draft.key} onChange={(e) => set({ key: e.target.value })} />
              <p id="flow-settings-key-help">{text(lang, "settings.keyHelp")}</p>
            </div>
            <div className={classes.field}>
              <label htmlFor="flow-settings-conflict">{text(lang, "settings.conflict")}</label>
              <select id="flow-settings-conflict" value={draft.conflict} onChange={(e) => set({ conflict: e.target.value as Conflict })}>
                {CONFLICTS.map((c) => (
                  <option key={c} value={c}>
                    {text(lang, `settings.conflict.${c}`)}
                  </option>
                ))}
              </select>
            </div>
          </>
        )}
        <div className={classes.field}>
          <label htmlFor="flow-settings-saved">{text(lang, "settings.saved")}</label>
          <input
            id="flow-settings-saved"
            type="text"
            inputMode="numeric"
            maxLength={5}
            aria-describedby="flow-settings-saved-help"
            aria-invalid={problems.saved === undefined ? undefined : true}
            value={draft.saved}
            onChange={(e) => set({ saved: e.target.value })}
          />
          <p id="flow-settings-saved-help">{text(lang, "settings.savedHelp")}</p>
          {problems.saved !== undefined && <p className={classes.fieldError}>{text(lang, problems.saved)}</p>}
        </div>
        <div className={classes.field}>
          <label htmlFor="flow-settings-notes">{text(lang, "settings.notes")}</label>
          <textarea
            id="flow-settings-notes"
            rows={3}
            maxLength={11000}
            aria-describedby="flow-settings-notes-help"
            aria-invalid={problems.notes === undefined ? undefined : true}
            value={draft.notes}
            onChange={(e) => set({ notes: e.target.value })}
          />
          <p id="flow-settings-notes-help">{text(lang, "settings.notesHelp")}</p>
          {problems.notes !== undefined && <p className={classes.fieldError}>{text(lang, problems.notes)}</p>}
        </div>
        <div className={classes.field}>
          <label htmlFor="flow-settings-tags">{text(lang, "settings.tags")}</label>
          <input id="flow-settings-tags" type="text" maxLength={2000} aria-describedby="flow-settings-tags-help" value={draft.tags} onChange={(e) => set({ tags: e.target.value })} />
          <p id="flow-settings-tags-help">{text(lang, "settings.tagsHelp")}</p>
        </div>
        <IconPicker lang={lang} name="flow-settings-icon" value={draft.icon} onChange={(icon) => set({ icon })} />
        <button type="submit" className={classes.btn} data-pk-variant="secondary">
          {text(lang, "settings.apply")}
        </button>
      </fieldset>
    </form>
  );
}

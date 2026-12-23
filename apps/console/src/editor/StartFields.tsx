// The start fields of a trigger a person starts (manual@1, api@1, mcp@1):
// a list to add, name, type, order and remove the fields the start asks for,
// without the source view (spec E Q1). The rules of what is written are in
// `startFields.ts`.
//
// Use:
//   <StartFields lang id schema={trigger.input_schema} checked onChange />
// - `schema`: the trigger's stored `input_schema` (or undefined). Read once
//   when the component mounts; give it a `key` to start afresh.
// - `onChange({ schema, valid })` fires after every edit by the person, never
//   on mount. `schema` is the `input_schema` to store (undefined: leave the
//   trigger without one); an unchanged list gives the stored schema back,
//   deep-equal. `valid` is false while a field has a problem: the caller
//   then refuses to apply and sets `checked`.
// - `checked`: show the problems at their fields (after a refused apply);
//   problems of a field the person has left are shown anyway.
// - A field the list cannot represent stays as stored, read-only, with a hint
//   to the source view; it can still be moved or removed.
// - `startFieldsValid(schema)`-like checks are not needed by the caller: the
//   last `valid` is the state.

import { classes, type Language } from "@papaia/kit";
import { useRef, useState, type ReactElement } from "react";
import { text, type TextKey } from "../i18n";
import { keyFromLabel, newField, readStartFields, START_KINDS, startFieldProblems, writeStartFields, type StartField, type StartKind } from "./startFields";
import "./startFields.css";

export interface StartFieldsChange {
  readonly schema: Record<string, unknown> | undefined;
  readonly valid: boolean;
}

export interface StartFieldsProps {
  readonly lang: Language;
  /** Prefix of the ids of the controls. */
  readonly id: string;
  readonly schema: unknown;
  readonly checked?: boolean;
  readonly onChange: (change: StartFieldsChange) => void;
}

export function StartFields(props: StartFieldsProps): ReactElement {
  const { lang, id } = props;
  const original = useRef(props.schema);
  const [fields, setFields] = useState<readonly StartField[]>(() => readStartFields(props.schema).fields);
  const [left, setLeft] = useState<ReadonlySet<string>>(new Set());
  const problems = startFieldProblems(fields);

  const update = (next: readonly StartField[]): void => {
    setFields(next);
    props.onChange({ schema: writeStartFields(next, original.current), valid: startFieldProblems(next).size === 0 });
  };
  const change = (uid: string, edit: Partial<StartField>): void => {
    update(
      fields.map((f) => {
        if (f.uid !== uid) {
          return f;
        }
        const next = { ...f, ...edit };
        // A new field's key follows its label until a key is typed.
        if (edit.label !== undefined && !f.keyTyped) {
          const taken = new Set(fields.filter((o) => o.uid !== uid).map((o) => o.key));
          return { ...next, key: keyFromLabel(edit.label, taken) };
        }
        return next;
      }),
    );
  };
  const move = (index: number, by: number): void => {
    const next = [...fields];
    const [item] = next.splice(index, 1);
    if (item !== undefined) {
      next.splice(index + by, 0, item);
      update(next);
    }
  };
  const add = (): void => {
    const field = newField(new Set(fields.map((f) => f.key)));
    update([...fields, field]);
    // The new field's label takes the focus once it is drawn.
    requestAnimationFrame(() => document.getElementById(`${id}-${field.uid}-label`)?.focus());
  };

  return (
    <section className="flow-start-fields" aria-labelledby={`${id}-start-fields`}>
      <h3 id={`${id}-start-fields`}>{text(lang, "startFields.title")}</h3>
      <p>{text(lang, "startFields.intro")}</p>
      {fields.length === 0 && <p className="flow-start-fields-none">{text(lang, "startFields.none")}</p>}
      <ol className="flow-start-fields-list">
        {fields.map((field, index) => {
          const base = `${id}-${field.uid}`;
          const name = field.label.trim() !== "" ? field.label.trim() : field.key;
          const shown = (props.checked === true || left.has(field.uid) ? problems.get(field.uid) : undefined) ?? [];
          const has = (problem: string): boolean => shown.some((p) => p === problem);
          const error = (keys: readonly TextKey[], at: string): ReactElement | null => {
            const found = keys.filter(has);
            return found.length === 0 ? null : (
              <p id={`${base}-${at}-error`} className={classes.fieldError}>
                {found.map((k) => text(lang, k)).join(" ")}
              </p>
            );
          };
          const invalid = (keys: readonly TextKey[]) => (keys.some(has) ? { "aria-invalid": true as const } : {});
          const described = (keys: readonly TextKey[], at: string, help?: string) => {
            const ids = [help, keys.some(has) ? `${base}-${at}-error` : undefined].filter((x) => x !== undefined);
            return ids.length === 0 ? {} : { "aria-describedby": ids.join(" ") };
          };
          const renamed = field.originalKey !== undefined && field.originalKey !== field.key;
          return (
            <li key={field.uid}>
              <fieldset
                className="flow-start-field"
                data-kept={field.kept ? "" : undefined}
                onBlur={(event) => {
                  if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
                    setLeft((old) => new Set([...old, field.uid]));
                  }
                }}
              >
                <legend>{text(lang, "startFields.fieldNamed", { n: String(index + 1), name: name === "" ? text(lang, "startFields.unnamed") : name })}</legend>
                {field.kept ? (
                  <p className="flow-start-field-kept">{text(lang, "startFields.kept", { key: field.key })}</p>
                ) : (
                  <>
                    <div className={classes.field}>
                      <label htmlFor={`${base}-label`}>{text(lang, "startFields.label")}</label>
                      <input
                        id={`${base}-label`}
                        type="text"
                        maxLength={200}
                        value={field.label}
                        {...invalid(["startFields.labelMissing"])}
                        {...described(["startFields.labelMissing"], "label")}
                        onChange={(e) => change(field.uid, { label: e.target.value })}
                      />
                      {error(["startFields.labelMissing"], "label")}
                    </div>
                    <div className={classes.field}>
                      <label htmlFor={`${base}-key`}>{text(lang, "startFields.key")}</label>
                      <input
                        id={`${base}-key`}
                        type="text"
                        maxLength={63}
                        spellCheck={false}
                        value={field.key}
                        {...invalid(["startFields.keyInvalid", "startFields.keyTaken"])}
                        {...described(["startFields.keyInvalid", "startFields.keyTaken"], "key", `${base}-key-help`)}
                        onChange={(e) => change(field.uid, { key: e.target.value.trim(), keyTyped: true })}
                      />
                      <p id={`${base}-key-help`}>
                        {renamed ? text(lang, "startFields.keyRenamed", { old: field.originalKey ?? "" }) : text(lang, "startFields.keyHelp")}
                      </p>
                      {error(["startFields.keyInvalid", "startFields.keyTaken"], "key")}
                    </div>
                    <div className={classes.field}>
                      <label htmlFor={`${base}-kind`}>{text(lang, "startFields.kind")}</label>
                      <select id={`${base}-kind`} value={field.kind} onChange={(e) => change(field.uid, { kind: e.target.value as StartKind, example: "" })}>
                        {START_KINDS.map((k) => (
                          <option key={k} value={k}>
                            {text(lang, `startFields.kind.${k}`)}
                          </option>
                        ))}
                      </select>
                    </div>
                    {field.kind === "choice" && (
                      <div className={classes.field}>
                        <label htmlFor={`${base}-options`}>{text(lang, "startFields.options")}</label>
                        <textarea
                          id={`${base}-options`}
                          rows={3}
                          maxLength={4000}
                          value={field.options.join("\n")}
                          {...invalid(["startFields.optionsMissing"])}
                          {...described(["startFields.optionsMissing"], "options", `${base}-options-help`)}
                          onChange={(e) => change(field.uid, { options: e.target.value.split("\n") })}
                        />
                        <p id={`${base}-options-help`}>{text(lang, "startFields.optionsHelp")}</p>
                        {error(["startFields.optionsMissing"], "options")}
                      </div>
                    )}
                    <div className={`${classes.field} flow-start-field-check`}>
                      <input id={`${base}-required`} type="checkbox" checked={field.required} onChange={(e) => change(field.uid, { required: e.target.checked })} />
                      <label htmlFor={`${base}-required`}>{text(lang, "startFields.required")}</label>
                    </div>
                    <div className={classes.field}>
                      <label htmlFor={`${base}-help`}>{text(lang, "startFields.help")}</label>
                      <input id={`${base}-help`} type="text" maxLength={500} value={field.help} onChange={(e) => change(field.uid, { help: e.target.value })} />
                    </div>
                    <div className={classes.field}>
                      <label htmlFor={`${base}-example`}>{text(lang, "startFields.example")}</label>
                      <Example lang={lang} id={`${base}-example`} field={field} invalid={has("startFields.exampleInvalid")} onChange={(example) => change(field.uid, { example })} />
                      <p id={`${base}-example-help`}>{text(lang, "startFields.exampleHelp")}</p>
                      {error(["startFields.exampleInvalid"], "example")}
                    </div>
                  </>
                )}
                <div className="flow-start-field-actions">
                  <button type="button" className={classes.btn} data-pk-variant="ghost" disabled={index === 0} onClick={() => move(index, -1)}>
                    {text(lang, "startFields.up")}
                  </button>
                  <button type="button" className={classes.btn} data-pk-variant="ghost" disabled={index === fields.length - 1} onClick={() => move(index, 1)}>
                    {text(lang, "startFields.down")}
                  </button>
                  <button type="button" className={classes.btn} data-pk-variant="ghost" onClick={() => update(fields.filter((f) => f.uid !== field.uid))}>
                    {text(lang, "startFields.remove")}
                  </button>
                </div>
              </fieldset>
            </li>
          );
        })}
      </ol>
      <button type="button" className={classes.btn} onClick={add}>
        {text(lang, "startFields.add")}
      </button>
    </section>
  );
}

/** The example of a field in a control of its kind. */
function Example(props: { readonly lang: Language; readonly id: string; readonly field: StartField; readonly invalid: boolean; readonly onChange: (example: string) => void }): ReactElement {
  const { lang, id, field } = props;
  const common = {
    id,
    "aria-describedby": props.invalid ? `${id}-help ${id}-error` : `${id}-help`,
    ...(props.invalid ? { "aria-invalid": true as const } : {}),
  };
  if (field.kind === "boolean" || field.kind === "choice") {
    const options = field.kind === "boolean" ? [{ value: "true", label: text(lang, "startFields.yes") }, { value: "false", label: text(lang, "startFields.no") }] : field.options.filter((o) => o.trim() !== "").map((o) => ({ value: o, label: o }));
    return (
      <select {...common} value={field.example} onChange={(e) => props.onChange(e.target.value)}>
        <option value="">{text(lang, "startFields.exampleNone")}</option>
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label}
          </option>
        ))}
        {field.example !== "" && !options.some((o) => o.value === field.example) && <option value={field.example}>{field.example}</option>}
      </select>
    );
  }
  if (field.kind === "long") {
    return <textarea {...common} rows={3} maxLength={4000} value={field.example} onChange={(e) => props.onChange(e.target.value)} />;
  }
  return (
    <input
      {...common}
      type={field.kind === "date" ? "date" : "text"}
      inputMode={field.kind === "integer" ? "numeric" : field.kind === "number" ? "decimal" : undefined}
      maxLength={1000}
      value={field.example}
      onChange={(e) => props.onChange(e.target.value)}
    />
  );
}

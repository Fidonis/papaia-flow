import { classes, type Language } from "@papaia/kit";
import { text } from "./i18n";
import { fieldMessage, type Field, type FieldError, type Values } from "./fieldRules";

export interface FormFieldsProps {
  readonly lang: Language;
  readonly fields: readonly Field[];
  readonly values: Values;
  readonly errors: readonly FieldError[];
  readonly onChange: (name: string, value: string | boolean) => void;
  /** Prefix of the ids, for a second form on the same page (the editor's preview). */
  readonly idPrefix?: string;
}

// From this length on a text gets several lines, so that a person sees what they wrote.
const LONG_TEXT = 1000;

// Fields with their labels, never keys or JSON (FL-08); the message stands at
// the field and is named by it (aria-describedby).
export function FormFields({ lang, fields, values, errors, onChange, idPrefix = "" }: FormFieldsProps) {
  return (
    <>
      {fields.map((f) => {
        const id = `${idPrefix}field-${f.name}`;
        const error = errors.find((e) => e.field === f.name);
        const message = error === undefined ? null : fieldMessage(lang, error, f.label);
        const described = message === null ? undefined : `${id}-error`;
        const value = values[f.name];
        const common = {
          id,
          name: f.name,
          required: f.required,
          "aria-invalid": message !== null,
          "aria-describedby": described,
        };
        let control;
        if (f.kind === "boolean") {
          control = (
            <input {...common} type="checkbox" checked={value === true} onChange={(e) => onChange(f.name, e.target.checked)} />
          );
        } else if (f.kind === "choice") {
          control = (
            <select {...common} value={typeof value === "string" ? value : ""} onChange={(e) => onChange(f.name, e.target.value)}>
              <option value="">{text(lang, "form.choose")}</option>
              {(f.options ?? []).map((o) => (
                <option key={String(o)} value={String(o)}>
                  {String(o)}
                </option>
              ))}
            </select>
          );
        } else if (f.kind === "text" && f.secret !== true && (f.max_length ?? 0) >= LONG_TEXT) {
          control = (
            <textarea {...common} rows={4} maxLength={f.max_length} value={typeof value === "string" ? value : ""} onChange={(e) => onChange(f.name, e.target.value)} />
          );
        } else {
          const numeric = f.kind === "number" || f.kind === "integer";
          // A secret field is masked and never offered for autofill (FLO-53-A6).
          const secret = f.secret === true && f.kind === "text";
          const type = f.kind === "date" ? "date" : numeric ? "number" : secret ? "password" : "text";
          control = (
            <input
              {...common}
              type={type}
              autoComplete={secret ? "off" : undefined}
              min={f.min}
              max={f.max}
              step={f.kind === "number" ? "any" : undefined}
              value={typeof value === "string" ? value : ""}
              onChange={(e) => onChange(f.name, e.target.value)}
            />
          );
        }
        return (
          <div key={f.name} className={classes.field}>
            <label htmlFor={id}>
              {f.label}
              {f.required ? ` (${text(lang, "form.requiredMark")})` : ""}
            </label>
            {control}
            {message !== null && (
              <p id={described} className={classes.fieldError}>
                {message}
              </p>
            )}
          </div>
        );
      })}
    </>
  );
}

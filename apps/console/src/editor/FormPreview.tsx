// The preview of a built-in form in the editor (FL-04 no. 11, FLO-10-A1): the
// form of a form trigger or of a form step as the person filling it in sees
// it, drawn by the same component as the form page (FormView) from the same
// fields, switchable to 320 px. The browser's checks work as on the page;
// nothing is ever sent from the preview.

import { useState, type ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { checkFields, fieldsOf, type FieldError, type Values } from "../fieldRules";
import { FormView } from "../Forms";
import { text } from "../i18n";
import { findStep, triggersOf, type Definition } from "./structure";

export const FORM_TRIGGER = "form@1";

export interface PreviewForm {
  readonly title: string;
  readonly description: string | null;
  readonly schema: unknown;
}

function record(value: unknown): Readonly<Record<string, unknown>> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

function plain(value: unknown): string | null {
  return typeof value === "string" && value.trim() !== "" ? value.trim() : null;
}

/**
 * The form of step or trigger `id`, or null when it has none: the input schema
 * of a form trigger, titled as flow-api titles the form page (the trigger's
 * title, else the workflow's), or the `form.schema` of a form step.
 */
export function formOf(definition: Definition, id: string): PreviewForm | null {
  const trigger = triggersOf(definition).find((t) => t.id === id);
  const meta = record(definition.metadata) ?? {};
  if (trigger !== undefined) {
    if (trigger.type !== FORM_TRIGGER) {
      return null;
    }
    return {
      title: plain(trigger.title) ?? plain(meta.title) ?? plain(meta.name) ?? id,
      description: plain(trigger.description) ?? plain(meta.description),
      schema: record(trigger.input_schema) ?? { type: "object" },
    };
  }
  const step = findStep(definition, id)?.step;
  const form = record(step?.form);
  if (step === undefined || form === null) {
    return null;
  }
  return { title: plain(step.title) ?? id, description: null, schema: form.schema ?? null };
}

export function FormPreview({ lang, form }: { readonly lang: Language; readonly form: PreviewForm }): ReactElement {
  const [narrow, setNarrow] = useState(false);
  const [values, setValues] = useState<Values>({});
  const [errors, setErrors] = useState<readonly FieldError[]>([]);
  const fields = fieldsOf(form.schema);
  return (
    <section className="flow-editor-panel flow-editor-preview" aria-labelledby="flow-editor-preview">
      <h3 id="flow-editor-preview">{text(lang, "editor.formPreview")}</h3>
      <p className="flow-editor-block-text">{text(lang, "editor.previewNote")}</p>
      <div className={classes.formActions}>
        <button type="button" className={classes.btn} aria-pressed={narrow} onClick={() => setNarrow(!narrow)}>
          {text(lang, "editor.previewNarrow")}
        </button>
      </div>
      <div className="flow-editor-preview-frame" data-narrow={narrow ? "" : undefined}>
        <FormView
          lang={lang}
          title={form.title}
          description={form.description}
          fields={fields}
          values={values}
          errors={errors}
          sending={false}
          onChange={(name, value) => setValues((v) => ({ ...v, [name]: value }))}
          onSubmit={() => setErrors(checkFields(fields, values))}
          idPrefix="preview-"
        />
      </div>
    </section>
  );
}

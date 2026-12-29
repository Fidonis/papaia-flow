// "Weitere Einstellungen › KI-Verordnung" (feedback 2026-12-30): the category
// of the workflow under Regulation (EU) 2024/1689, which the release check
// asks for as soon as the workflow has a language-model step. A high-risk use
// names its area of Annex III; a use with transparency duties confirms that
// the people concerned are told. "Prohibited" is never offered: such a
// workflow is never released. The other statements of data protection stay
// in the definition (Code-Ansicht).

import type { ReactElement } from "react";
import { classes, type Language } from "@papaia/kit";
import { text, type TextKey } from "../i18n";
import type { Definition } from "./structure";
import { AI_ACT_FIELD, ANNEX_FIELD, COMPLIANCE_SECTION, DISCLOSURE_FIELD } from "./jump";

export const AI_ACT_CHOICES = ["minimal", "transparency", "high_risk", "not_ai"] as const;
export const ANNEX_AREAS = [
  "biometrics",
  "critical_infrastructure",
  "education",
  "employment",
  "essential_services",
  "law_enforcement",
  "migration",
  "justice",
] as const;

function complianceOf(definition: Definition): Record<string, unknown> {
  const spec = (definition.spec ?? {}) as Record<string, unknown>;
  const raw = spec.compliance;
  return raw !== null && typeof raw === "object" && !Array.isArray(raw) ? (raw as Record<string, unknown>) : {};
}

/** The definition with the statements changed; an empty value removes its key, an empty block the block. */
export function withCompliance(definition: Definition, changes: Readonly<Record<string, unknown>>): Definition {
  const next: Record<string, unknown> = { ...complianceOf(definition) };
  for (const [key, value] of Object.entries(changes)) {
    if (value === undefined || value === "" || value === false) {
      delete next[key];
    } else {
      next[key] = value;
    }
  }
  const spec: Record<string, unknown> = { ...((definition.spec ?? {}) as Record<string, unknown>) };
  if (Object.keys(next).length === 0) {
    delete spec.compliance;
  } else {
    spec.compliance = next;
  }
  return { ...definition, spec } as Definition;
}

export function ComplianceFields(props: {
  readonly lang: Language;
  readonly definition: Definition;
  readonly readOnly: boolean;
  readonly onApply: (next: Definition) => void;
}): ReactElement {
  const { lang, definition, readOnly, onApply } = props;
  const c = complianceOf(definition);
  const category = typeof c.ai_act === "string" ? c.ai_act : "";
  const area = typeof c.annex_iii_area === "string" ? c.annex_iii_area : "";
  const known = category === "" || (AI_ACT_CHOICES as readonly string[]).includes(category);
  return (
    <section id={COMPLIANCE_SECTION} tabIndex={-1} className="flow-editor-compliance" aria-labelledby={`${COMPLIANCE_SECTION}-title`}>
      <h3 id={`${COMPLIANCE_SECTION}-title`}>{text(lang, "compliance.title")}</h3>
      <div className={classes.field} data-jump-target="">
        <label htmlFor={AI_ACT_FIELD}>{text(lang, "compliance.aiAct")}</label>
        <select
          id={AI_ACT_FIELD}
          value={category}
          disabled={readOnly}
          onChange={(event) => {
            const value = event.target.value;
            onApply(
              withCompliance(definition, {
                ai_act: value,
                // The area belongs to a high-risk use only; the notice to transparency duties.
                ...(value !== "high_risk" ? { annex_iii_area: undefined } : {}),
                ...(value !== "transparency" ? { ai_disclosure: undefined } : {}),
              }),
            );
          }}
        >
          <option value="">{text(lang, "compliance.aiActNone")}</option>
          {!known && (
            <option value={category} disabled>
              {category}
            </option>
          )}
          {AI_ACT_CHOICES.map((choice) => (
            <option key={choice} value={choice}>
              {text(lang, `compliance.aiAct.${choice}` as TextKey)}
            </option>
          ))}
        </select>
      </div>
      {category === "high_risk" && (
        <div className={classes.field} data-jump-target="">
          <label htmlFor={ANNEX_FIELD}>{text(lang, "compliance.annex")}</label>
          <select id={ANNEX_FIELD} value={area} disabled={readOnly} onChange={(event) => onApply(withCompliance(definition, { annex_iii_area: event.target.value }))}>
            <option value="">{text(lang, "compliance.aiActNone")}</option>
            {ANNEX_AREAS.map((choice) => (
              <option key={choice} value={choice}>
                {text(lang, `compliance.annex.${choice}` as TextKey)}
              </option>
            ))}
          </select>
        </div>
      )}
      {category === "transparency" && (
        <div className={classes.field} data-jump-target="">
          <label className="flow-editor-check">
            <input
              id={DISCLOSURE_FIELD}
              type="checkbox"
              checked={c.ai_disclosure === true}
              disabled={readOnly}
              onChange={(event) => onApply(withCompliance(definition, { ai_disclosure: event.target.checked }))}
            />{" "}
            {text(lang, "compliance.disclosure")}
          </label>
        </div>
      )}
      <p className="flow-editor-compliance-note">{text(lang, "compliance.more")}</p>
    </section>
  );
}

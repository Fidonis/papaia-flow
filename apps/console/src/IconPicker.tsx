// The choice of a workflow's symbol: one radio per symbol of the closed list,
// drawn from the kit's sprite, named for screen readers and as a tooltip.
// Folded, it shows the chosen symbol and opens the grid on demand.
import type { ReactElement } from "react";
import type { Language } from "@papaia/kit";
import { text, type TextKey } from "./i18n";
import { Icon } from "./kit";
import { iconOf, WORKFLOW_ICONS, type WorkflowIcon } from "./workflowIcons";

function Choices({ lang, name, value, onChange }: { readonly lang: Language; readonly name: string; readonly value: WorkflowIcon; readonly onChange: (icon: WorkflowIcon) => void }) {
  return (
    <div className="flow-icons-grid">
      {WORKFLOW_ICONS.map((icon) => {
        const label = text(lang, `icon.${icon}` as TextKey);
        return (
          <label key={icon} className="flow-icon-choice" title={label}>
            <input type="radio" name={name} value={icon} checked={value === icon} aria-label={label} onChange={() => onChange(icon)} />
            <Icon name={iconOf(icon)} size="md" />
          </label>
        );
      })}
    </div>
  );
}

export function IconPicker({
  lang,
  name,
  value,
  onChange,
  disabled = false,
  folded = false,
}: {
  readonly lang: Language;
  /** The name of the radio group, unique on the page. */
  readonly name: string;
  readonly value: WorkflowIcon;
  readonly onChange: (icon: WorkflowIcon) => void;
  readonly disabled?: boolean;
  /** Show the chosen symbol and open the grid only on demand. */
  readonly folded?: boolean;
}): ReactElement {
  if (folded) {
    return (
      <details className="flow-icons flow-icons-folded">
        <summary>
          {text(lang, "icon.legend")}: <Icon name={iconOf(value)} /> {text(lang, `icon.${value}` as TextKey)}
          <span className="flow-icons-change">{text(lang, "icon.change")}</span>
        </summary>
        <fieldset disabled={disabled}>
          <legend className="flow-icons-hidden">{text(lang, "icon.legend")}</legend>
          <Choices lang={lang} name={name} value={value} onChange={onChange} />
        </fieldset>
      </details>
    );
  }
  return (
    <fieldset className="flow-icons" disabled={disabled}>
      <legend>{text(lang, "icon.legend")}</legend>
      <Choices lang={lang} name={name} value={value} onChange={onChange} />
    </fieldset>
  );
}

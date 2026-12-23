// The choice of a workflow's symbol: one radio per symbol of the closed list,
// drawn from the kit's sprite, named for screen readers and as a tooltip.
import type { ReactElement } from "react";
import type { Language } from "@papaia/kit";
import { text, type TextKey } from "./i18n";
import { Icon } from "./kit";
import { WORKFLOW_ICONS, type WorkflowIcon } from "./workflowIcons";

export function IconPicker({
  lang,
  name,
  value,
  onChange,
  disabled = false,
}: {
  readonly lang: Language;
  /** The name of the radio group, unique on the page. */
  readonly name: string;
  readonly value: WorkflowIcon;
  readonly onChange: (icon: WorkflowIcon) => void;
  readonly disabled?: boolean;
}): ReactElement {
  return (
    <fieldset className="flow-icons" disabled={disabled}>
      <legend>{text(lang, "icon.legend")}</legend>
      <div className="flow-icons-grid">
        {WORKFLOW_ICONS.map((icon) => {
          const label = text(lang, `icon.${icon}` as TextKey);
          return (
            <label key={icon} className="flow-icon-choice" title={label}>
              <input type="radio" name={name} value={icon} checked={value === icon} aria-label={label} onChange={() => onChange(icon)} />
              <Icon name={icon} size="md" />
            </label>
          );
        })}
      </div>
    </fieldset>
  );
}

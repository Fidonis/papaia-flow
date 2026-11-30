// Switch between tiles and a list (Formulare, Vorlagen).

import { Icon } from "./Icon";

/** Tiles or list, remembered per person in this browser (Abläufe, Formulare, Vorlagen). */
export function ViewSwitch({ value, onChange, testId }: { value: "karten" | "liste"; onChange: (v: "karten" | "liste") => void; testId: string }) {
  return (
    <div className="segmented" role="radiogroup" aria-label="Darstellung">
      <button type="button" role="radio" aria-checked={value === "karten"} className={value === "karten" ? "is-on" : ""} onClick={() => onChange("karten")} data-testid={`${testId}-cards`}>
        <Icon name="grid" size={14} /> Kacheln
      </button>
      <button type="button" role="radio" aria-checked={value === "liste"} className={value === "liste" ? "is-on" : ""} onClick={() => onChange("liste")} data-testid={`${testId}-list`}>
        <Icon name="list" size={14} /> Liste
      </button>
    </div>
  );
}

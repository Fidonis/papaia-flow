import type { BlockChoice, Definition } from "../../src/editor/structure";

export const BLOCKS: readonly BlockChoice[] = [
  { type: "form@1", kind: "trigger", name: "Formular ausgefüllt" },
  { type: "approval@1", kind: "step", name: "Genehmigung" },
  { type: "mail/send@1", kind: "step", name: "E-Mail senden" },
  { type: "set@1", kind: "step", name: "Werte setzen" },
  { type: "parallel@1", kind: "step", name: "Gleichzeitig", template: { branches: [{ steps: [] }, { steps: [] }] } },
];

export function emptyDraft(): Definition {
  return {
    apiVersion: "flow.papaia/v1beta1",
    kind: "Workflow",
    metadata: { name: "leave-request", title: "Urlaubsantrag" },
    spec: { triggers: [], steps: [] },
  };
}

/** Five steps after a trigger, the third one with two branches. */
export function fiveSteps(): Definition {
  return {
    apiVersion: "flow.papaia/v1beta1",
    kind: "Workflow",
    metadata: { name: "purchase", title: "Bestellung" },
    spec: {
      triggers: [{ id: "request", type: "form@1", title: "Bestellantrag" }],
      steps: [
        { id: "check", type: "set@1", title: "Prüfen" },
        { id: "lead", type: "approval@1", title: "Teamleitung" },
        {
          id: "both",
          type: "parallel@1",
          title: "Beide",
          branches: [{ steps: [{ id: "mail", type: "mail/send@1", title: "Mail" }] }, { steps: [] }],
        },
        { id: "book", type: "set@1", title: "Buchen" },
        { id: "done", type: "mail/send@1", title: "Bestätigen" },
      ],
    },
  };
}

/** The definition without the presentation parts (`spec.ui`, `ui` of steps). */
export function withoutUi(definition: Definition): unknown {
  return JSON.parse(JSON.stringify(definition), (key, value: unknown) => (key === "ui" ? undefined : value));
}

/** Every key anywhere in the definition. */
export function keys(value: unknown, out: Set<string> = new Set()): Set<string> {
  if (Array.isArray(value)) {
    value.forEach((item) => keys(item, out));
  } else if (value !== null && typeof value === "object") {
    for (const [key, item] of Object.entries(value)) {
      out.add(key);
      keys(item, out);
    }
  }
  return out;
}

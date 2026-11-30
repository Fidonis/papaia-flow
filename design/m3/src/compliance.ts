// Compliance fields of a workflow (spec.compliance, ADR 0073) and the fixed
// sentences approvers read. Mock values; the product derives the sentences in
// flow-release (explain.py) and the gaps in flow-definition (compliance.py),
// never with a language model.

export interface Compliance {
  purpose?: string;
  purposeCategory?: string;
  subjects?: (keyof typeof SUBJECTS)[];
  legalBasis?: keyof typeof LEGAL_BASIS;
  legalReference?: string;
  balancingReference?: string;
  consentReference?: string;
  retention?: { cls: keyof typeof RETENTION; years?: number; reference?: string };
  aiAct?: keyof typeof AI_ACT;
  annexArea?: string;
  disclosure?: boolean;
  dpia?: { status: "done" | "not_required"; reference: string };
}

export const LEGAL_BASIS = {
  consent: "Einwilligung (Art. 6 Abs. 1 lit. a DSGVO)",
  contract: "Vertrag (Art. 6 Abs. 1 lit. b DSGVO)",
  legal_obligation: "rechtliche Verpflichtung (Art. 6 Abs. 1 lit. c DSGVO)",
  vital_interests: "lebenswichtige Interessen (Art. 6 Abs. 1 lit. d DSGVO)",
  public_task: "öffentliche Aufgabe (Art. 6 Abs. 1 lit. e DSGVO)",
  legitimate_interests: "berechtigtes Interesse (Art. 6 Abs. 1 lit. f DSGVO)",
  not_personal: "keine personenbezogenen Daten",
} as const;

export const SUBJECTS = {
  employees: "Beschäftigte",
  applicants: "Bewerbende",
  customers: "Kundschaft",
  suppliers: "Lieferanten",
  children: "Kinder",
} as const;

export const RETENTION = {
  default: "Standardfristen der Installation",
  buchungsbeleg: "Buchungsbeleg",
  handelsbrief: "Handelsbrief",
  aktenplan: "nach Aktenplan",
  custom: "eigene Frist",
} as const;

export const AI_ACT = {
  not_ai: "kein KI-System",
  minimal: "minimales Risiko",
  transparency: "Transparenzpflicht (Art. 50)",
  high_risk: "Hochrisiko nach Anhang III",
  prohibited: "verbotene Praktik (Art. 5)",
} as const;

// Purpose categories of the installation, as Studio's preset "codetermined".
export const CODETERMINATION = {
  allowed: ["absence_statistics_aggregated"],
  case_by_case: ["training_overview_aggregated", "shift_coverage_aggregated", "workforce_planning", "onboarding"],
  forbidden: ["employee_ranking", "employee_scoring", "llm_employee_evaluation", "emotion_inference", "recruitment_screening"],
};

export const COMPLIANCE: Record<string, Compliance> = {
  r1: {
    purpose: "Anfragen von Kunden beantworten",
    subjects: ["customers"],
    legalBasis: "contract",
    retention: { cls: "handelsbrief" },
    aiAct: "transparency",
    disclosure: true,
  },
  r4: {
    purpose: "Anschaffungen beantragen und genehmigen",
    subjects: ["suppliers"],
    legalBasis: "legal_obligation",
    legalReference: "§ 147 AO",
    retention: { cls: "buchungsbeleg" },
    aiAct: "not_ai",
  },
  r7: {
    purpose: "Neue Mitarbeitende einrichten",
    purposeCategory: "onboarding",
    subjects: ["employees"],
    legalBasis: "contract",
    legalReference: "§ 26 Abs. 1 Satz 1 BDSG",
    retention: { cls: "default" },
  },
};

const PERSONAL = new Set(["personenbezogen", "Beschäftigtendaten", "vertraulich"]);

/** Studio's route: forbidden, information only, consent, or not needed. */
export function worksCouncilRoute(c: Compliance | undefined, dataClass: string): "not_required" | "info" | "approval" | "forbidden" {
  const employees = dataClass === "Beschäftigtendaten" || (c?.subjects ?? []).some((s) => s === "employees" || s === "applicants");
  if (!employees) return "not_required";
  const cat = c?.purposeCategory ?? "";
  if (CODETERMINATION.forbidden.includes(cat)) return "forbidden";
  return CODETERMINATION.allowed.includes(cat) ? "info" : "approval";
}

export type Line = { text: string; gap?: boolean; advice?: boolean };

/** The sentences of the approval screen, in the order of explain.py, with
 * what blocks the release (gap) and what only advises (advice). */
export function explain(c: Compliance | undefined, dataClass: string): Line[] {
  const out: Line[] = [];
  const personal = PERSONAL.has(dataClass);
  const gap = (text: string) => out.push({ text, gap: true });
  out.push(c?.purpose ? { text: `Zweck: „${c.purpose}“.` } : { text: "Zweck: nicht angegeben.", gap: personal });
  out.push({ text: `Datenklasse: ${dataClass}.` });
  if (c?.legalBasis) {
    out.push({ text: `Rechtsgrundlage: ${LEGAL_BASIS[c.legalBasis]}${c.legalReference ? `, ${c.legalReference}` : ""}.` });
  } else {
    out.push({ text: "Rechtsgrundlage: nicht angegeben.", gap: personal });
  }
  if (c?.subjects?.length) out.push({ text: `Betroffene: ${c.subjects.map((s) => SUBJECTS[s]).join(", ")}.` });
  else if (personal) gap("Betroffene Personen: nicht angegeben.");
  if (c?.purposeCategory) out.push({ text: `Zweckkategorie: ${c.purposeCategory}.` });
  if (c?.retention) {
    const r = c.retention;
    out.push({ text: `Aufbewahrung: ${RETENTION[r.cls]}${r.years ? `, ${r.years} Jahre` : ""}${r.reference ? `, ${r.reference}` : ""}.` });
  } else if (personal) gap("Aufbewahrung: nicht angegeben.");
  if ((c?.legalBasis === "legal_obligation" || c?.legalBasis === "public_task") && !c.legalReference)
    gap("Die Rechtsvorschrift fehlt (Art. 6 Abs. 3 DSGVO).");
  if (c?.legalBasis === "legitimate_interests" && !c.balancingReference) gap("Der Nachweis der Interessenabwägung fehlt.");
  if (c?.legalBasis === "consent" && !c.consentReference) gap("Wo die Einwilligungen dokumentiert sind, fehlt.");
  if (c?.legalReference && /§\s*26\s*Abs\.\s*1\s*Satz\s*1\s*BDSG/.test(c.legalReference))
    out.push({ text: "§ 26 Abs. 1 Satz 1 BDSG trägt seit dem EuGH-Urteil C-34/21 nicht allein; die Grundlage nach Art. 6 DSGVO zählt.", advice: true });
  if (c?.aiAct) out.push({ text: `KI-Verordnung: ${AI_ACT[c.aiAct]}${c.annexArea ? `, ${c.annexArea}` : ""}.` });
  if (c?.aiAct === "transparency" && c.disclosure) out.push({ text: "Betroffene erfahren, dass Inhalte erzeugt sind." });
  if (c?.aiAct === "transparency" && !c.disclosure) gap("Der Hinweis auf erzeugte Inhalte fehlt (Art. 50).");
  if (c?.dpia) out.push({ text: `Datenschutz-Folgenabschätzung: ${c.dpia.reference}.` });
  const route = worksCouncilRoute(c, dataClass);
  if (route === "approval") out.push({ text: "Betriebsrat: Zustimmung nötig." });
  if (route === "info") out.push({ text: "Betriebsrat: Information mit Widerspruchsfrist." });
  if (route === "forbidden") gap("Dieser Zweck ist verboten und wird nie freigegeben.");
  if (dataClass === "Beschäftigtendaten" && !c?.purposeCategory) gap("Zweckkategorie: nicht angegeben.");
  return out;
}

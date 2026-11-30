// Types of the clickable designs. Mock data only; nothing here is the product
// model. The block tree mirrors the block structure of the definition format
// (AR-11): sequences, branches of a decision, parallel strands, a loop body
// and a try/catch pair. There are no free edges and no stored positions
// (FA-13); arrangement is a property of the view.

import type { IconName } from "./papaia/icons";
import type { RuleSet } from "./rules";

export type { IconName };

export type RoleId = "sachbearbeitung" | "pruefung" | "datenverantwortung" | "admin";

export interface Role {
  id: RoleId;
  person: string;
  label: string;
  description: string;
  /** May switch a field to an expression ("fx"). */
  expert: boolean;
}

export type GroupId = "ausloeser" | "menschen" | "ki" | "systeme" | "ablauf";

export type FieldType =
  | "text"
  | "textarea"
  | "select"
  | "roles"
  | "duration"
  | "data"
  | "template"
  | "connection"
  | "number"
  | "toggle"
  | "time"
  | "formfields"
  | "rules";

export interface Field {
  key: string;
  label: string;
  help: string;
  type: FieldType;
  options?: string[];
  required?: boolean;
  /** Plain-language message when the field is required and empty. */
  missing?: string;
  /** A warning that does not block, e.g. a very wide audience. */
  warn?: (v: ConfigValue) => string | undefined;
  placeholder?: string;
  /** Option section the field belongs to; without one it is a basic field. */
  section?: string;
  /** Default shown and used when the field was never set. */
  default?: ConfigValue;
  /** Rule fields offered by a "rules" field. */
  ruleSource?: "mail" | "file";
  min?: number;
  max?: number;
  unit?: string;
}

export interface Output {
  key: string;
  label: string;
  sample: string;
}

export type Effect = "none" | "read" | "write" | "send" | "person";

export interface BlockType {
  kind: string;
  group: GroupId;
  label: string;
  description: string;
  icon: IconName;
  trigger?: boolean;
  /** Container blocks hold nested sequences. */
  container?: "decision" | "parallel" | "loop" | "try" | "outcome";
  effect: Effect;
  /** Roles that may use the block; other roles do not see it. */
  allowed: RoleId[];
  /** Why a role does not see it (shown as a count with this reason). */
  hiddenReason?: string;
  fields: Field[];
  outputs: Output[];
  /** What the step does in a test run, in plain words. */
  testNote?: string;
  /** Key setting in plain words, shown under the title on the canvas. */
  summary?: (c: Config) => string;
  /** Option sections shown open at the top; all others sit behind
   * "Unternehmenseinstellungen". */
  primary?: string[];
  /** Closed-state summary line per option section. */
  sections?: Record<string, (c: Config) => string>;
  /** Blocks often used right after this one ("Häufig danach"). */
  next?: string[];
}

/** A value from an earlier step (older form; text fields now hold tokens). */
export interface DataRef {
  ref: string; // "<stepId>.<outputKey>"
}

export type ConfigValue = string | number | boolean | string[] | DataRef | Condition | FormFieldDef[] | RuleSet | undefined;
export type Config = Record<string, ConfigValue>;

/** One condition of the first round; read as a rule set (see rules.ts). */
export interface Condition {
  left?: DataRef;
  op: "ist" | "ist nicht" | "enthält" | "ist leer" | "ist nicht leer";
  right?: string;
}

export type FormFieldKind = "Text" | "Langer Text" | "Zahl" | "Datum" | "Auswahl" | "Ja/Nein" | "E-Mail" | "Datei" | "Abschnitt";

export interface FormFieldDef {
  label: string;
  kind: FormFieldKind;
  required: boolean;
  /** Help text under the field, for the person filling in. */
  help?: string;
  placeholder?: string;
  /** Choices of an "Auswahl" field. */
  options?: string[];
  /** Limits: number range, text length, or file size in MB. */
  min?: number;
  max?: number;
  /** Allowed file types of a "Datei" field. */
  accept?: string[];
  /** Show the field only when another field has this value. */
  showIf?: { field: string; value: string };
}

export interface Branch {
  id: string;
  label: string;
  steps: Step[];
  /** Decision branches carry rules; the last one is "Sonst". */
  condition?: Condition;
  rules?: RuleSet;
  otherwise?: boolean;
  /** Fixed outcome of a lookup (abstention code of the knowledge map). */
  code?: string;
}

export interface Step {
  id: string;
  kind: string;
  title?: string;
  config: Config;
  branches?: Branch[];
  /** Kept in the flow but skipped when it runs. */
  disabled?: boolean;
  /** Drafted from a description; the person should check it. */
  review?: boolean;
}

export type WorkflowStatus = "aktiv" | "entwurf" | "pruefung";

/** A point on the canvas (computed layout and drag-and-drop only). */
export interface Pos {
  x: number;
  y: number;
}

/** A note on a step. The layout places it beside its step; it has no
 * position of its own and changes nothing in the logic. */
export interface StickyNote {
  id: string;
  /** Step the note belongs to. */
  attachedTo: string;
  text: string;
  colour: "gelb" | "blau" | "gruen" | "rosa" | "grau";
}

export interface Constant {
  name: string;
  value: string;
}

export interface Workflow {
  id: string;
  name: string;
  folder: string;
  description: string;
  status: WorkflowStatus;
  dataClass: "intern" | "personenbezogen" | "Beschäftigtendaten" | "vertraulich";
  version: number;
  trigger: Step | null;
  steps: Step[];
  owner: string;
  lastChange: string;
  constants?: Constant[];
  /** Workflow-wide options (notifications, run time). */
  settings?: Config;
  /** Notes on steps (cosmetic; placed by the layout beside their step). */
  notes?: StickyNote[];
}

export interface SampleEvent {
  id: string;
  label: string;
  description: string;
  /** Overrides for outputs, keyed "<stepId>.<outputKey>". */
  values: Record<string, string>;
  /** Id of a sample mail: the trigger filter decides whether it starts. */
  mail?: string;
}

export type PayloadView = "voll" | "geschwärzt" | "zurückgehalten";

export interface RunStep {
  stepId: string;
  label: string;
  state: "erfolgreich" | "übersprungen" | "wartet" | "fehlgeschlagen" | "läuft";
  at: string;
  identity: string;
  data: { label: string; value: string; personal?: boolean }[];
}

export interface Run {
  id: string;
  workflowId: string;
  workflowName: string;
  state: "erfolgreich" | "läuft" | "wartet auf Freigabe" | "fehlgeschlagen" | "braucht Anmeldung";
  started: string;
  trigger: string;
  steps: RunStep[];
}

export interface Task {
  id: string;
  kind: "freigabe" | "anmeldung" | "ueberfaellig" | "release";
  title: string;
  detail: string;
  due: string;
  overdue?: boolean;
  forPerson?: string; // acting on behalf
  roles: RoleId[];
  workflowId?: string;
  draft?: string;
}

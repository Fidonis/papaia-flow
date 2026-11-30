// Library data of the designs: the folder tree (the folder RBAC of M2: a
// role is bound to a folder and holds for everything below it), shares of
// flows, folders and forms, favourites, and the published forms. Mock data
// only; the product reads all of this from flow-api.

import { R1, R4, R7, RECHNUNG, URLAUB, BERICHT } from "./data";
import type { RoleId, Workflow } from "./types";

// --- People and groups ----------------------------------------------------------

export interface Principal {
  id: string;
  name: string;
  kind: "person" | "gruppe";
  detail: string;
}

export const PRINCIPALS: Principal[] = [
  { id: "p-ulla", name: "Ulla Beispiel", kind: "person", detail: "Sachbearbeitung Vertrieb" },
  { id: "p-rita", name: "Rita Prüfer", kind: "person", detail: "Fachliche Prüfung" },
  { id: "p-adam", name: "Adam Admin", kind: "person", detail: "Administration" },
  { id: "p-otto", name: "Otto Operator", kind: "person", detail: "Betrieb" },
  { id: "p-dora", name: "Dora Daten", kind: "person", detail: "Datenverantwortung" },
  { id: "p-max", name: "Max Neu", kind: "person", detail: "Vertrieb, seit 1.11." },
  { id: "g-vertrieb", name: "Team Vertrieb", kind: "gruppe", detail: "12 Personen" },
  { id: "g-einkauf", name: "Team Einkauf", kind: "gruppe", detail: "5 Personen" },
  { id: "g-personal", name: "Team Personal", kind: "gruppe", detail: "4 Personen" },
  { id: "g-alle", name: "Alle Mitarbeitenden", kind: "gruppe", detail: "142 Personen" },
  { id: "g-leitung", name: "Leitungen", kind: "gruppe", detail: "9 Personen" },
];

/** Who the design's viewer is, per role switch. */
export const ME: Record<RoleId, string> = { sachbearbeitung: "p-ulla", pruefung: "p-rita", datenverantwortung: "p-dora", admin: "p-adam" };

// --- Share roles (map onto the M2 roles and folder bindings) --------------------

export type ShareRole = "ansehen" | "ausfuehren" | "bearbeiten" | "pruefen";

export const SHARE_ROLES: { id: ShareRole; label: string; m2: string; text: string }[] = [
  { id: "ansehen", label: "Ansehen", m2: "flow-user, Lesen", text: "Sieht den Ablauf und seine Läufe, ohne Inhalte personenbezogener Daten. Kann nichts ändern." },
  { id: "ausfuehren", label: "Starten", m2: "flow-user, Starten", text: "Kann den Ablauf von Hand starten und eigene Läufe sehen." },
  { id: "bearbeiten", label: "Bearbeiten", m2: "flow-author", text: "Kann Entwürfe ändern, testen und zur Freigabe einreichen. Aktiv wird eine Änderung erst nach der Freigabe." },
  { id: "pruefen", label: "Prüfen und freigeben", m2: "flow-reviewer", text: "Prüft eingereichte Fassungen und gibt sie frei. Nie die eigene Einreichung (Vier-Augen-Prinzip)." },
];

const RANK: Record<ShareRole, number> = { ansehen: 0, ausfuehren: 1, bearbeiten: 2, pruefen: 3 };
export const rankOf = (r: ShareRole) => RANK[r];

/** Highest share role the viewer may hand on, per design role. */
export const MAX_GRANT: Record<RoleId, ShareRole | null> = { sachbearbeitung: "bearbeiten", pruefung: "pruefen", datenverantwortung: "ansehen", admin: "pruefen" };

export interface Share {
  principal: string;
  role: ShareRole;
  until?: string;
  /** Inherited from this folder; cannot be changed here. */
  from?: string;
}

// --- Folders ------------------------------------------------------------------------

export interface Folder {
  path: string;
  name: string;
  shares: Share[];
}

export const FOLDERS: Folder[] = [
  { path: "/", name: "Alle Ordner", shares: [{ principal: "p-adam", role: "pruefen" }] },
  { path: "/Vertrieb", name: "Vertrieb", shares: [{ principal: "g-vertrieb", role: "ausfuehren" }, { principal: "p-ulla", role: "bearbeiten" }, { principal: "p-rita", role: "pruefen" }] },
  { path: "/Vertrieb/Berichte", name: "Berichte", shares: [{ principal: "g-leitung", role: "ansehen" }] },
  { path: "/Einkauf", name: "Einkauf", shares: [{ principal: "g-einkauf", role: "ausfuehren" }, { principal: "p-ulla", role: "bearbeiten" }, { principal: "p-rita", role: "pruefen" }] },
  { path: "/Personal", name: "Personal", shares: [{ principal: "g-personal", role: "bearbeiten" }, { principal: "p-ulla", role: "bearbeiten" }, { principal: "p-dora", role: "pruefen" }] },
  { path: "/Personal/Onboarding", name: "Onboarding", shares: [] },
  { path: "/Meine Abläufe", name: "Meine Abläufe", shares: [] },
];

export const folderOf = (path: string) => FOLDERS.find((f) => f.path === path);

export const parentsOf = (path: string): string[] => {
  const parts = path.split("/").filter(Boolean);
  return ["/", ...parts.map((_, i) => `/${parts.slice(0, i + 1).join("/")}`)];
};

/** Shares that reach `path` from its folders above, marked with their origin. */
export const inheritedShares = (path: string): Share[] =>
  parentsOf(path).flatMap((p) => (folderOf(p)?.shares ?? []).map((s) => ({ ...s, from: folderOf(p)?.name ?? p })));

// --- Library entries ----------------------------------------------------------------

export interface FlowMeta {
  /** Folder path in the tree. */
  path: string;
  shares: Share[];
  lastRun: string;
  runs7d: number;
  health: "gut" | "warnung" | "fehler" | "keine";
  healthText: string;
  level: "G" | "T" | "H" | "K";
  /** Shared with the viewer directly (not via a folder). */
  sharedWith?: RoleId[];
  archived?: boolean;
  recent?: number;
}

const copy = (w: Workflow, id: string, patch: Partial<Workflow>): Workflow => ({ ...structuredClone(w), id, ...patch });

/** Flows in the library beyond the three reference flows. */
export const MORE_FLOWS: Workflow[] = [
  copy(RECHNUNG, "rechnung-flow", { status: "aktiv", version: 4, owner: "Ulla Beispiel", lastChange: "02.11.2026", folder: "Einkauf" }),
  copy(URLAUB, "urlaub-flow", { status: "aktiv", version: 2, owner: "Dora Daten", lastChange: "28.10.2026", folder: "Personal" }),
  copy(BERICHT, "bericht-flow", { status: "entwurf", version: 0, owner: "Ulla Beispiel", lastChange: "gestern", folder: "Berichte" }),
  copy(R1, "anfragen-alt", { name: "Anfragen beantworten (alte Fassung)", status: "aktiv", version: 1, owner: "Max Neu", lastChange: "03.06.2026", folder: "Vertrieb" }),
];

export const META: Record<string, FlowMeta> = {
  r1: { path: "/Vertrieb", shares: [{ principal: "p-max", role: "ansehen", until: "31.12.2026" }], lastRun: "heute 09:12", runs7d: 214, health: "warnung", healthText: "Gestern 1 Fehler, beim 2. Versuch geklappt", level: "H", recent: 1 },
  r4: { path: "/Einkauf", shares: [], lastRun: "noch nie", runs7d: 0, health: "keine", healthText: "Noch nicht aktiv: in Prüfung", level: "T", recent: 2 },
  r7: { path: "/Personal/Onboarding", shares: [{ principal: "p-otto", role: "bearbeiten" }], lastRun: "noch nie", runs7d: 0, health: "keine", healthText: "Entwurf", level: "H", recent: 3 },
  "rechnung-flow": { path: "/Einkauf", shares: [], lastRun: "heute 08:40", runs7d: 61, health: "gut", healthText: "Alle Läufe der letzten 7 Tage in Ordnung", level: "T" },
  "urlaub-flow": { path: "/Personal", shares: [{ principal: "g-alle", role: "ausfuehren" }], lastRun: "heute 10:05", runs7d: 37, health: "gut", healthText: "Alle Läufe der letzten 7 Tage in Ordnung", level: "H", sharedWith: ["sachbearbeitung"] },
  "bericht-flow": { path: "/Vertrieb/Berichte", shares: [], lastRun: "noch nie", runs7d: 0, health: "keine", healthText: "Entwurf", level: "T", recent: 4 },
  "anfragen-alt": { path: "/Vertrieb", shares: [], lastRun: "03.06.2026", runs7d: 0, health: "keine", healthText: "Archiviert, startet nicht mehr", level: "H", archived: true },
};

export const metaOf = (w: Workflow): FlowMeta =>
  META[w.id] ?? { path: "/Meine Abläufe", shares: [], lastRun: "noch nie", runs7d: 0, health: "keine", healthText: "Entwurf", level: "G", recent: 0 };

// --- Published forms --------------------------------------------------------------------

export interface PublishedForm {
  id: string;
  flowId: string;
  title: string;
  description: string;
  path: string;
  /** Who may fill it in (separate from who may edit the flow). */
  audience: string[];
  inStudio: boolean;
  submissions7d: number;
  since: string;
}

export const FORMS: PublishedForm[] = [
  { id: "urlaubsantrag", flowId: "urlaub-flow", title: "Urlaubsantrag", description: "Urlaub beantragen; die Leitung entscheidet, Sie bekommen Bescheid.", path: "/Personal", audience: ["Alle Mitarbeitenden"], inStudio: true, submissions7d: 37, since: "28.10.2026" },
  { id: "anschaffung", flowId: "r4", title: "Antrag auf Anschaffung", description: "Etwas kaufen lassen: Angebot hochladen, zwei Leitungen geben frei.", path: "/Einkauf", audience: ["Alle Mitarbeitenden"], inStudio: true, submissions7d: 0, since: "nach Freigabe" },
];

export const formUrl = (id: string) => `https://flow.beispiel.intern/f/${id}`;

export const studioUrl = (id: string) => `https://studio.beispiel.intern/a/flow-${id}`;

# papaia Flow and papaia Studio — integration concept (draft)

Status: draft for M3, round 3 of the designs. Shown in the clickable designs
on the page "Studio" (`#/studio`, `design/m3/src/Forms.tsx`, `StudioPreview`).
Studio was studied read-only (`papaia-studio/apps/console`: catalog, my apps,
runner, reviews, deputies, `layout/AppLayout`, `layout/navigation.ts`, the
German messages). Nothing of Studio is changed by this concept.

## Goal

A person who works with papaia should not notice where Studio ends and Flow
begins. Studio builds and runs apps; Flow automates processes. Where both
meet — starting something, approving something, standing in for someone —
they use the same words, the same shell and the same places.

## What is shared

| Area | Shared | How |
|---|---|---|
| Brand | papaia mark, wordmark with product name, tagline "by Fidonis", Manrope / IBM Plex Sans, navy and gold | Same brand layer; branding (name, tagline, logo, primary colour) is set once per installation in the manager and read by both |
| Shell | Sidebar grouped by task, top bar with theme, help and person, command palette, toasts, light/dark/system | Flow copies the console tokens and components (Apache-2.0, see `THIRD_PARTY_LICENSES.md`); long term a shared package |
| Navigation | Section names "Apps / Arbeiten", "Bauen", "Prüfen", "Verwaltung" | Flow uses: Arbeiten (Übersicht, Aufgaben, Formulare), Bauen (Abläufe, Vorlagen), Prüfen (Läufe), Verwaltung (Einstellungen) |
| App switcher | Studio, Flow, Manager in the sidebar | Same menu in all three; entries hidden when the person has no role in a product |
| Identity | One sign-in (Keycloak), same roles source | SSO via the IdP; no product-specific accounts |
| Tone | Formal "Sie", plain language, no technical terms in the default view | Flow follows Studio's message style |
| Tasks | One place for "what needs me" | See below |
| Deputies | One deputy setting per person and period | See below |

## Released Flow forms in Studio

- A form trigger can be published "in papaia Studio" (setting
  "Veröffentlichung" of the form trigger, on by default).
- Studio shows each released form as a tile in **Katalog** (for everyone the
  form is shared with) and in **Meine Apps** (for the owner of the flow).
  The tile carries "Formular aus Flow", the folder, the risk level and
  "Starten".
- "Starten" opens the form. Inside Studio the form is rendered by Flow
  (Flow owns the form definition, validation and submission); Studio
  provides only the frame and the navigation.
- After submission the person sees Flow's confirmation page; "Status
  ansehen" links to the run in Flow (only the parts the person may see).
- Tasks that the run creates for the person (approvals, follow-up forms)
  appear in Flow's "Aufgaben"; Studio's tile links there.

## Who owns what

| Topic | Owner | The other side |
|---|---|---|
| Form definition, fields, validation, conditional fields | Flow | Studio renders the tile, not the fields |
| Who may start a form | Flow (form sharing, separate from flow editing rights) | Studio filters the catalog by that list |
| Catalog listing, search, tiles, "Meine Apps" | Studio | Flow pushes title, description, folder, risk level, icon |
| Runs, journal, identity per step | Flow | Studio links, never copies run data |
| Approvals of runs (person steps) | Flow | Listed in the shared task inbox |
| Release review of apps | Studio | — |
| Release review of flows | Flow | Same reviewer pool and deputies |
| Branding | Manager | Studio and Flow read it |
| Deputies | One source (proposal: Studio's `/me/deputies`, extended by Flow's scopes) | Flow reads deputies for its approvals and release reviews |

## Tasks and deputies

Studio has review deputies with a period, chosen from people who hold the
same review role, and a capacity view for administrators. Flow has deputies
for release decisions (ADR 0058) and, from M3, for person steps. Proposal:

1. One deputy record per person: deputy, period, scopes (Studio reviews,
   Flow release reviews, Flow approvals). The rule "the deputy must hold the
   role themselves" applies to every scope (no rights escalation).
2. One task inbox. Each product contributes its items through an interface
   (title, due date, link, product); the inbox lives in the product the
   person opens, both show the same list. Flow's side is built: format
   `papaia.task-item/1` and `GET /api/v1/me/tasks` (ADR 0071). The inbox
   itself lives in Studio (decision C6).
3. Overdue items and escalations (ADR 0059) are shown with the same labels
   in both products.

## Visual base

Studio's look is the base (tokens, components, spacing, icons). On top the
papaia brand: navy as primary, gold as accent for state marks (active item,
favourite, pinned position), Manrope for the brand and headings, IBM Plex
Sans for text. The contrast of every token pair is checked in light and dark
(`design/m3/scripts/contrast.mjs`).

## Open interface questions

1. **Catalog feed.** Does Flow push released forms to Studio (event on
   activation and retirement), or does Studio pull a list from Flow's API?
   Proposal: Flow emits an event, Studio keeps a read model; the tile is
   removed when the flow is retired or archived.
2. **Embedding.** Is the form rendered in Studio's runner frame (sandboxed
   iframe, ADR-0010 of Studio) or by a native Studio component with Flow's
   form schema? The runner's sandbox forbids form submission
   (`form-action 'none'`); a Flow form would need a bridge call instead.
3. **Data class.** A form that collects personal data gets which ceiling in
   Studio's information-flow guard (Studio ADR-0020/0031)? Proposal: the
   flow's data class becomes the tile's label.
4. **Task inbox API.** Common item format and who stores the read state.
5. **Deputy record.** Which product stores it, and how the other one is
   notified of changes.
6. **Naming.** Studio's administration has an item for data flows between
   apps; Flow's "Abläufe" must not be confused with it. Proposal: Studio
   keeps its term, Flow always says "Abläufe" in German and "Flow" as the
   product name.
7. **Branding source.** Does each product read branding from the manager at
   start-up, or is it part of the IdP theme?

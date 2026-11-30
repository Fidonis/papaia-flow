# M3 — reviews of the round-3 designs and round 4

Three independent reviews of round 3 (`design/m3`, commit b78edbe), each
without knowledge of the others' results:

* **Accessibility and administration**: WCAG 2.1 AA with keyboard, screen
  reader names, reflow at 320 px and text spacing; plus the view of an
  administrator, works council and data protection officer.
* **Heuristic expert review**: Nielsen's heuristics over the editor, the
  library, sharing, forms and tasks; enterprise mailbox and per-step settings.
* **Persona walkthroughs**: a clerk in sales (R1), a team lead in purchasing
  (R4), a reviewer in HR (R7) and a data owner, each with a concrete task.

Round 4 addresses the findings below. The column "Round 4" says what was
built; "open" names what stays for the formative test with real participants
(WP12) or for the product.

## P0: correctness and safety

| # | Finding | Round 4 |
|---|---|---|
| 1 | Four-eyes bypass: moving or reordering a step in the design was counted as a cosmetic change and could be adopted by one person | Every move is listed as "Schritt verschoben: „X“ von … nach …", a new order of cases or branches as "Reihenfolge der Wege geändert"; both need review. Only names, arrangement, notes and frames are cosmetic (after round 4: names and notes). **Product checked:** `flow-release` classifies step reorder, case and branch reorder and moves into, out of and between containers as `behaviour`, because the canonical JSON keeps array order; only `ui` and titles are non-behavioural. No product fix needed; `packages/flow-release/tests/test_structural_changes.py` pins it. The free-layout ADR draft now stores layout in `spec.ui.layout` |
| 2 | "Testen" ignored the trigger filter: a mail the filter rejects passed the test | Test and the 20-mail check share one verdict (`filter.ts`). A filtered sample ends with "würde nicht starten (Grund)", all steps skipped, never a passed test. The last 20 mails are test samples. After a filter change the goal line says "Als Nächstes: mit den letzten 20 Mails prüfen"; the result scrolls into view; "x von 20 würden starten" stands next to the button |
| 3 | Free drag: boxes could overlap; dropping on a connector did nothing visible; the grip was hidden | A dragged step never lands on another (nudged to the nearest free place). Dropping on a "+" asks "Im Ablauf hierher verschieben?"; elsewhere a hint says "Nur Anordnung geändert". The grip is always visible. **After round 4:** free drag removed by the client (error-prone); moving is only "⋯ › Verschieben" |
| 4 | Reviewer view lacked who must approve, why the level, data, diff; showed a bare "T"; review opened the editor in edit mode; approve advanced without confirmation | Release task shows "Wer muss zustimmen?" with live status per slot, "Warum diese Stufe?", data class, retention, who sees run content, the list of changes, and the configured level name. "Ansehen" opens a read-only review mode. Approve asks for confirmation with an optional comment; afterwards "Erledigt" with a link "Nächste Aufgabe", no auto-advance. Dora Daten (data owner) is selectable as a role |
| 5 | Readiness: an empty "Wer darf es abschicken?" still counted as ready; after submit the hint stayed "Als Nächstes: einreichen"; draft and live were confusable | "Wer darf es abschicken?" is required; "Alle Mitarbeitenden" is a choice with a warning naming 142 people. After submit: "Eingereicht. Wartet auf Prüfung". The save line says "Entwurf, noch nicht aktiv (es läuft Version N)" |
| 6 | Natural-language draft dropped unknown parts silently, ignored "Formular" and "Mail an …", kept the default name; checklist listed a step twice | Each part maps to a block or to a placeholder "Nicht erkannt: „…“"; a banner says "x von y Teilen erkannt". "Formular" sets the form trigger, "Mail an <Adresse>" a mail step with the recipient; the description becomes the name. The checklist groups problems per step |

## P1: works council, data protection and enterprise

| Finding | Round 4 |
|---|---|
| Mailbox: no connection model, trusted results, SCL, quarantine owner, AV, macros, nested archives, total size, backfill cap, loop protection, circuit breaker | Section "Verbindung" (Graph with application access policy, EWS, IMAP OAuth; service account and its owner). Security: trusted `authserv-id`, ARC, SCL −1…9, AV result, macro files, nested archives, size per attachment and per mail, password-protected and encrypted mails, quarantine reviewer with release and 14-day retention. Fetch: backfill cap. On error: loop protection, circuit breaker |
| Retention and redaction texts promised too much | Retention names content, attachments, test samples, quarantine (14 days) and debug logs (7 days), legal hold; redaction names the categories it detects and says what it does not. The mailbox data class can only raise the flow's class. Storage location and the way to Art. 15/17 and the Art. 30 record are named |
| 20-mail preview showed content to anyone editing | Redacted by default; full preview needs the right "Mailvorschau"; every access is logged with person, time and purpose |
| Per-step settings claimed "nie doppelt" | Idempotency key defined (run and step, per item, or a value of the trigger); no "exactly once" claim; an uncertain outcome halts with "Ergebnis unklar". Retries only on transient errors by default. After the last try: list "Zur Nacharbeit" (dead letter, manual retry). Concurrency per flow plus the administration's limit per target system |
| Section names differed between blocks | One set: "Bei Fehler", "Nur ausführen, wenn …", "Doppelte und Menge" |
| Inspector showed all enterprise sections at once | "Welche Mails?" opens by default with the three toggles, "Nur Mails mit PDF-Anhang" and "+ Regel"; everything else sits behind "Unternehmenseinstellungen (n geändert)". Summaries wrap instead of being cut. Segmented controls only when the choices fit one line |
| Erlaubte-Anhänge trap (people expected it to filter mails) | Help says it does not filter mails and points to "Nur Mails mit PDF-Anhang" |
| Decisions | React Flow attribution visible again (ADR 0003). Folder owners may grant "prüfen". Branding central in Manager with an optional per-product override ([`client-input.md`](client-input.md)) |

## P1: accessibility (WCAG 2.1 AA)

| Finding | Round 4 |
|---|---|
| Positions only by mouse (2.1.1) | Alt+arrow moves a focused step, note or frame by one grid step (8 px), with Shift by five; Alt+Ctrl+arrow resizes a frame; the position is announced in a live region. **After round 4:** removed with free positioning |
| Note and frame grips not reachable | Grips are buttons with a name that explains the keys. **After round 4:** notes have no position of their own, frames are gone |
| React Flow labels in English | `ariaLabelConfig` in German |
| Colour swatches without state | `aria-pressed`, German colour names; targets at least 24 × 24 px |
| Required fields not marked | "· Pflicht" in the label, `aria-required` on the reject reason |

## Built late in round 4

| Finding | Round 4 |
|---|---|
| No place for the works agreement | Settings page "Betriebsvereinbarung und Datenschutz": per-person reports only per flow or pseudonymised (locked by the agreement), locked monitoring options, personal mailboxes only with a purpose and consent, the "Mailvorschau" right, retention defaults and ceilings, legal hold, the Art. 30 record, a search for Art. 15 and 17 requests with deletion evidence, the Art. 13 notice on forms |
| Sharing | Search, groups marked as synced from Entra ID, warning before a large group, expiry at most 12 months, inherited rights show their expiry, inline role change, "Direkt geteilt mit", "Wer hat Zugriff und warum?" with the periodic review, link to the audit log with an explanation of the chain; folder owners may grant "prüfen"; nobody approves their own change |
| Branding | Central in Manager with an optional override for Flow; dark primary colour with a contrast check, logo alt text, mail sender, imprint and privacy links; errors with `aria-invalid` and `aria-describedby`; labelled colour and hex fields |
| Suite | Manager appears in the app switcher only for administrators and opens a placeholder; the navigation reads "Aufgaben, 3 neu"; settings page with one H1 |

## Open after round 4

Not built in round 4; carried into the next round or the product (also in
[`plan.md`](plan.md)):

* Layout at 1280 × 800: fit to width at a minimum zoom of 0.75, inspector as
  a slide-over below 1440 px, the app rail and the insert rail merged, no
  clipping below 64rem, branch joins on a dot.
* Form designer full screen with a field-type popover and drag reorder.
* Library polish: folder and owner under the name, pinned actions column,
  styled filters, consistent counts, all templates on "Neuer Ablauf".
* "Feld" list with common fields first; one test feedback surface with
  auto-pan; focus management after insert and in move mode.
* Favicon, dark-mode logo, mail templates and the login page belong to
  Manager and are only referenced here.
* Studio tiles and the Studio-styled preview shell (round 3 state kept).

For the formative test (WP12) with five participants per task, the following
can only be judged by real people: whether "Anordnung" versus "Im Ablauf
verschieben" is understood without the coach mark; whether the
"Unternehmenseinstellungen" group hides something people look for; whether
reviewers trust the slot status; whether the draft from a description is
used at all.

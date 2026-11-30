# M3 — usability review of the round-1 designs

Review of the clickable designs of round 1 (`design/m3`, commit 13d805e)
after the client's feedback that the editor "feels bulky and not pleasant to
use" ([`client-input.md`](client-input.md), item 5). The findings below were
collected in an expert walkthrough of R1, R4 and R7 and the guided path;
round 2 (`make design-m3`) addresses each one. An external usability expert
reviews round 2 again before the formative test (WP12).

## Findings and how round 2 addresses them

| # | Finding in round 1 | Round 2 |
|---|---|---|
| 1 | A freshly dropped step turns red at once; people read it as "I did something wrong" | A new step shows a neutral chip "Einrichten · 0 von 2". A field shows its message only after it was left, or after "Testen" or "Einreichen" |
| 2 | Little room for the canvas: catalogue with descriptions on the left, wide form on the right | Catalogue is an icon rail; "+" or "/" opens a search, a group opens a flyout; descriptions only in search and on hover. The side panel can be resized and hidden. The flow opens fitted to the view, or at a readable size from the top |
| 3 | "+" between every pair of steps adds noise | "+" shows on hover or focus; the one at the end (and in empty branches) stays. While dragging or moving, all valid places light up |
| 4 | Branch conditions are hidden in the side panel | The condition is on the branch pill ("Kategorie = „Spam“"); clicking the pill opens a sentence builder ("„Spam“ gilt, wenn alle dieser Regeln zutreffen"), the same rule builder as for the mailbox |
| 5 | Node shows block type and an overline; the person's own name is secondary | Title is the name of the step; subtitle is its key setting; icon and colour show the type |
| 6 | Toolbar with seven equal buttons, explicit "Speichern" | Autosave ("Gespeichert · 13:24") with undo history, status pill, "Testen" as primary action; "Einreichen" becomes primary only after a passed test. Text view, orientation, density, overview map are in the overflow menu |
| 7 | Deleting is only possible from the side panel, without a quick way back | Node menu: Duplizieren, Verschieben, Deaktivieren, Löschen, In „Bei Fehler absichern“ einpacken; toast "Schritt gelöscht · Rückgängig" |
| 8 | All fields of a step at once; "Erweitert" hides expressions for everybody | Tiers: 1–3 basic fields valid with their defaults; option sections with a summary line when closed ("Filter: 1 Regel aktiv · ohne automatische Antworten"); "fx" per field only for roles with the expert right. Help on focus or behind "i". 2–4 choices as segmented controls. A badge on the node when an option differs from its default |
| 9 | Value picker and text field are separate controls | One smart text field: "@" or "{ }" inserts a coloured value; hovering shows the sample; a preview line fills in sample values |
| 10 | The test run is a dialog and a separate panel | "Testen" runs on the canvas: running steps pulse, edges carry the run, each step gets a result chip with input and output in a popover. "Diesen Schritt testen" per step; the chosen sample is remembered per flow |
| 11 | Mailbox trigger has no filter ("apply rules") | "Welche Mails?" with quick toggles (automatic replies, newsletters, own team), "Mail muss alle/eine dieser Regeln erfüllen", rows of field, comparison and value chips (several chips = or), one group level, "Außer wenn …". Actions on the mail (mark as read, move, category). "Mit den letzten 20 Mails prüfen": ✓/✗ per mail, the deciding rule and the matched text, counter "Von 20 Mails hätten 6 den Ablauf gestartet"; a pasted or uploaded .eml can be tried too |
| 12 | Empty editor is an empty canvas | Start card "Wann soll es losgehen?" with trigger tiles, templates, and a description box that drafts a flow with each step marked "bitte prüfen"; "Ende" only once there is a step; smart defaults (mailbox of the trigger, reply to the sender); "Häufig danach" suggestions; command palette (Strg+K) and block search ("/"); goal text "Noch 2 Angaben, dann können Sie testen"; a small celebration after the first passed test; last-run health on each step of an active flow. Motion respects `prefers-reduced-motion` |
| 13 | Small things | React Flow attribution hidden on the canvas (allowed by its MIT licence) and named on the licence page; overview links not underlined; clicking a block inserts it after the selected step, not at the start |

Not built in round 2 (to discuss with the expert): sticky notes and group
frames as pure annotation; reordering steps by keyboard other than through
"Verschieben …" and the insertion points.

## Formative test plan (WP12)

Thresholds confirmed by the client: per task at least 4 of 5 participants
succeed; median time for the R1 dry run under 60 minutes (FA-41).

**Participants.** 5 business users per task, without programming or YAML
knowledge, from sales, purchasing and HR; none involved in the design.
Each gets the same 15-minute introduction (FA-42 training material, draft).

**Setting.** Product build of M3 on the dev stack with mock connections,
moderated, think-aloud, screen and voice recorded with consent (DSGVO:
consent form, recordings deleted after analysis, results pseudonymised).

**Definitions, fixed before the test.**

- *Success:* the participant reaches the stated end state without
  assistance, within the time limit of the task. A wrong but self-corrected
  path counts as success.
- *Assistance:* any hint from the moderator that names a control, a
  location or a next step ("look at the left", "try the menu"), or answers a
  question about how to proceed. Neutral prompts ("what are you looking
  for?", "please think aloud") are not assistance. A task with assistance
  counts as not successful.
- *Time:* from reading the task card to the participant saying "fertig" or
  the time limit.

**Tasks, in this order.**

| # | Task | End state | Time limit |
|---|---|---|---|
| 1 | Catalogue findability: add a step that sends a mail after "Anfrage einordnen" in R1 | "Mail senden" sits after that step | 3 min |
| 2 | Build one branch condition: add a decision "Ist es eine Reklamation?" that takes the way "Reklamation" when the category is "Reklamation" | Branch with the correct condition, "Sonst" unchanged | 6 min |
| 3 | Insert a value from an earlier step: the mail's subject should be "Re:" plus the subject of the incoming mail | Subject contains the value token of the trigger's subject | 4 min |
| 4 | Reorder steps and undo a deletion: move "Passende Unterlagen suchen" before "Ist es Spam?", then delete "Im CRM vermerken" and bring it back | Order changed; step restored | 5 min |
| 5 | Read test results: run a test with "Werbemail" and say which steps ran and what would have been sent | Correct answer from the canvas | 4 min |
| 6 | Understand error messages: in the R7 draft, explain both problems in own words and fix one | Correct explanation; one problem fixed | 6 min |
| 7 | Timed R1 dry run: build R1 from the template gallery to a passed test and submit it | R1 submitted after a passed test | 60 min |

**Analysis.** Per task: success rate, time, assistance given, observed
problems with severity (blocking, serious, minor). Findings go into the M3
report with the change each one led to.

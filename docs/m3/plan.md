# M3 plan — user interface

Milestone M3 of part 1 (1.11): editor, run view, task list, forms and test
runs, closed by a formative usability test (FA-41). Binding input from the
client: [`client-input.md`](client-input.md). Graph library and layout:
ADR 0003 (React Flow, computed layout, edges derived from the block
structure).

## Step 1 — clickable designs and client feedback (before the build-out)

Clickable designs on mock data under [`design/m3/`](../../design/m3/README.md)
(`make design-m3`), shown to the client before any product code of M3 is
written. They cover every screen of M3 with the reference workflows R1, R4
and R7 and a guided "first steps" path that builds a short R4 from scratch.

| Screen | What the design shows | Requirements |
|---|---|---|
| Start page | what needs me, my workflows, runs with problems, new workflow (guided, template, blank) | FA-29 (templates) |
| Editor: catalogue | grouped, searchable, plain-language names, icons; only blocks the person may use, hidden ones counted with the reason | FA-05, FA-18 |
| Editor: canvas | drag a block onto an insertion point; edges follow from the block structure; keyboard insert via the same points; undo/redo | D3, AR-11, FA-13, FA-28, FA-29 |
| Editor: forms | defaults, inline help, value picker with sample values, text with inserted values and preview; expressions only under "Erweitert" | FA-18, FA-29, FA-41 |
| Editor: validation | plain-language problems on the step and in a list, before saving | FA-14, FA-41 |
| Test run | sample event, decision of the approval, step-by-step on the canvas, what would be sent | FA-15, FA-29 |
| Release | changes in plain words, risk level with reasons, who approves and why, express path, cosmetic adoption | SE-12, SE-56, ADR 0048 |
| Text view | the same workflow as text (read-only in the design) | FA-29 |
| Run view | list and one run, identity per step, full / redacted / withheld by role, reasoned insight, break-glass note | FA-16, ADR 0060 |
| Task list | approvals with editable draft, acting on behalf, re-sign-in (`needs_reauth`), release review, overdue slots | FA-07, SE-28, ADR 0058, ADR 0059 |

Exit of step 1: the client has clicked through the designs and the feedback
is recorded in `client-input.md`; open questions below are answered.

## Work packages after step 1

| WP | Content | Requirements |
|---|---|---|
| WP1 | Console shell: sign-in (OIDC, PKCE), navigation, German and English, API client only on the published OpenAPI description | FA-12, FA-28 |
| WP2 | Catalogue from provider manifests and the person's rights of use; forms generated from capability schemas | FA-05, FA-18 |
| WP3 | Editor: block tree on the definition model, round trip with comments, computed layout, drag and keyboard insert, undo, concurrent-edit lock | FA-13, FA-28, FA-29, AR-11 |
| WP4 | Validation over the API with the same codes as `flow workflow validate`; plain-language texts per code | FA-14, SE-16 |
| WP5 | Value picker and expression help with preview on recorded sample data; single-step test | FA-29 |
| WP6 | Test runs: dry run with fixtures and virtual clock, run in `test`, regression files | FA-15 |
| WP7 | Release flow in the UI: diff as text, graphic and capability diff; submit, approve, activate, adopt | FA-17, ADR 0048 |
| WP8 | Run view: step tree, journal, identity per section, payload views, actions incl. `needs_review` | FA-16 |
| WP9 | Task list and forms: approvals, `form`, re-sign-in, acting on behalf beyond release decisions, due items | FA-07, FA-24, SE-28 |
| WP10 | Templates R1 to R8, A1 to A12, X1 with regression files | FA-03, FA-29 |
| WP11 | Carry-overs from M2: AR-45 (drifted release does not start runs), triggers of a provider with a pending registration, OP-26 overlay parameters, change windows (AR-32), live OpenBao in the dev stack | see `docs/m2/report.md` |
| WP12 | Formative usability test (FA-41) with protocol; thresholds confirmed (4 of 5 per case, median under 60 min), plan in `usability-review-r1.md` | FA-41 |

## Step 1, round 2 — after the client's feedback

The client answered the open questions of round 1 and asked for a friendlier
editor, more settings and the papaia look ([`client-input.md`](client-input.md),
2026-11-17). Round 2 of the designs (same place, `make design-m3`) changes:

| Area | Round 2 | Requirements |
|---|---|---|
| Look | Tokens, shell (sidebar, top bar), components and icons of the papaia console; light, dark and system theme | FA-28 |
| Arrangement | Structural only: move a step onto another insertion point (drag or "Verschieben …"), reorder branches by dragging their pill, collapse blocks into a summary, vertical or horizontal, compact or comfortable, overview map, focus on a branch; per person, not stored in the definition | FA-13, AR-11 |
| Risk levels | Labels and colours set by the administration ("Risikostufen"); G/T/H/K and their approvals fixed | SE-12 |
| Onboarding | Welcome on the start page, template gallery, guided first flow, empty editor with trigger tiles; dismiss and restart from "Hilfe" | FA-29, FA-42 |
| Settings | Rule builder (mailbox, file trigger, branch conditions) with a test on recent mails or files; per-step options for errors, time limit, schedule, duplicates, volume; flow-wide notifications, run time, fixed values, data class; every option has a default, help and plain-language checks | FA-18, FA-29, FA-41 |
| Approachability | Findings of the usability review and their changes: [`usability-review-r1.md`](usability-review-r1.md) | FA-41 |

Exit of step 1 (unchanged): the client has clicked through round 2 and the
external usability expert has reviewed it; findings recorded.

## Step 1, round 3 — after the client's feedback on round 2

Feedback recorded in [`client-input.md`](client-input.md) (round 2).
Round 3 of the designs changes:

| Area | Round 3 | Requirements |
|---|---|---|
| Brand | papaia mark and wordmark with "by Fidonis", Manrope / IBM Plex Sans self-hosted, navy primary with gold accent; branding configurable (name, tagline, logo, primary colour with contrast check); WCAG AA token check in light and dark | FA-28 |
| Studio | Shell and navigation grouped like Studio, app switcher, released forms as Studio tiles; [`studio-integration.md`](studio-integration.md) | — (new, see open questions) |
| Library | "Abläufe" with folder tree, search, filters, list and cards, favourites, recent; duplicate, move, share, archive | FA-12, M2 folder RBAC (ADR 0013) |
| Sharing | Share dialog for flows, folders and forms; roles mapped to flow-user, flow-author, flow-reviewer; inherited rights, expiry, chain note; no escalation | ADR 0013, ADR 0014 |
| Forms | Form designer (fields, sections, help, validation, conditions, upload, preview, confirmation), "Veröffentlicht" panel, "Formulare", filled-in form page | FA-07, FA-24 |
| Canvas | Free positions, notes, frames as layout metadata; "Neu anordnen"; snap, guides, multi-select | FA-13 (wording change proposed), AR-11; [`adr-draft-free-layout.md`](adr-draft-free-layout.md) |
| Settings | Mailbox: shared/delegated mailboxes, folders, headers, SPF/DKIM/DMARC, S/MIME/PGP, sensitivity, spam score, attachments, threads, dedup, polling/push, catch-up, post-processing, errors, retention, redaction. Every block: conditions, retries with backoff, time limit, concurrency, idempotency, result mapping, logging, data class, deadline and escalation | FA-18, FA-41 |

Exit of round 3: independent expert reviews and persona walkthroughs of
round 3; findings recorded.

## Step 1, round 4 — after three reviews of round 3

Findings and status: [`usability-review-r3.md`](usability-review-r3.md).
All six P0 findings are fixed in the designs and covered by browser tests.
The product check of P0 1 found no defect: `flow-release` already treats
reorders and moves as behaviour changes (`test_structural_changes.py`); the
free-layout ADR draft puts layout into `spec.ui.layout`.

After trying round 4 the client withdrew free positioning as error-prone
([`client-input.md`](client-input.md), decision 4). The designs are back to
the computed layout (ADR 0003, FA-13 as written); moving a step is only the
structural move "⋯ › Verschieben"; notes are attached to a step and placed
beside it; frames are gone. The free-layout ADR draft is rejected and kept
as a record. Open after round 4:
layout at 1280 × 800 (inspector as slide-over, merged rails), the full-screen
form designer, library polish, and the remaining branding assets, which
belong to Manager.

## Answers to the open questions of round 1

1. Insertion points instead of drawn edges: accepted, plus dynamic
   (structural) arrangement — see round 2.
2. Risk level names: gering / mittel / hoch / kritisch as defaults,
   configurable.
3. FA-41 thresholds confirmed: at least 4 of 5 per case, median under 60
   minutes. Test plan: [`usability-review-r1.md`](usability-review-r1.md).
4. Guided path: part of the product.

## Open questions after round 2

1. Sticky notes and group frames: wanted, plus free positions (answered in
   round 2 feedback; done in round 3).
2. Mailbox rule fields: more, "everything one wants in an enterprise"
   (answered; headers, authentication results, security and attachments
   added in round 3).
3. Who may switch fields to expressions ("fx"): still open.

## Open questions after round 3

1. FA-13: accept the proposed wording? Withdrawn: free positioning was
   removed after round 4; FA-13 stays as written.
2. Is the `layout` section part of the signed release artefact? Settled in
   round 4 (`spec.ui`); positions and frames are gone, notes stay in
   `spec.ui`.
3. Studio integration: catalog feed, embedding of forms in the runner,
   common task inbox and deputy record ([`studio-integration.md`](studio-integration.md)).
4. Sharing a flow with "Prüfen" beyond the folder: only the administration,
   or also the owner of the folder?
5. Branding: one setting in the manager for all products, or per product?

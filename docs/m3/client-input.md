# M3 — input from the client

Recorded on 2026-11-16 after the client looked at the editor prototype of
spike (d).

The prototype proved the round trip (MP-d) but is not the editor the client
expects. Binding for M3:

| Topic | Expectation | Requirement |
|---|---|---|
| Building flows | Steps are dragged from a visible block catalogue onto the canvas and connected there; keyboard use stays equivalent | D3, FA-05, FA-28 |
| Catalogue | Grouped, searchable, with plain-language names, short descriptions and icons; only blocks the person may use are shown | FA-05 |
| Audience | Business users without YAML or programming knowledge build R1, R4 and R7 after a short training; YAML stays available but is never required | FA-41 |
| Configuration | Forms with sensible defaults and inline help instead of raw expressions; expressions are an advanced option | FA-41 |
| Validation | Errors appear on the step they concern, in plain language, before saving | FA-41 |

Acceptance follows FA-41 (formative usability test in M3, accepting test in
M6). Early clickable designs are shown to the client before implementation.

## Carried over from M2

| Topic | Decision | Origin |
|---|---|---|
| Acting on behalf (SE-28) | In M2 a deputy acts for someone only in release decisions (`on_behalf_of`). Further actions on behalf of a person come with the task list of M3. | ADR 0058 |
| Due items | Escalated approval slots and overdue express reviews are listed by `flow release list --overdue`; the task list and the notifications of M3/M4 deliver them to flow-admin. | ADR 0059 |

## Feedback on the clickable designs (round 1)

Recorded on 2026-11-17 after the client clicked through the designs of step 1
(`design/m3`, commit 13d805e). Answers to the open questions of
[`plan.md`](plan.md) and further remarks:

| # | Topic | Answer | Consequence |
|---|---|---|---|
| 1 | Dropping blocks onto insertion points instead of drawing edges | Accepted; a dynamic arrangement is wanted as well | Structural arrangement only, no free positions (FA-13, AR-11): move steps onto another insertion point, reorder branches, collapse blocks, vertical or horizontal, compact or comfortable, overview map, focus on a branch; per person, never part of the definition |
| 2 | Names of the risk levels | Keep gering / mittel / hoch / kritisch as defaults, but configurable | Administration can set label and colour per level; the levels G/T/H/K and what they require stay fixed |
| 3 | FA-41 thresholds (at least 4 of 5 participants per case, median under 60 minutes) | Confirmed | Fixed for WP12 |
| 4 | Guided path | Into the product | Welcome on the start page, template gallery, guided first flow; can be dismissed and restarted from the help menu |
| 5 | Usability | Still feels bulky and not pleasant to use; an external usability expert is asked again | Usability review of round 1 and the changes of round 2: [`usability-review-r1.md`](usability-review-r1.md). The formative test stays in M3 (WP12) |
| 6 | Settings | Many more settings are expected, for example "apply rules" on the mailbox, such as a filter | Rule builder for the mailbox and file triggers and for branch conditions; further options per step (on error, time limit, schedule, duplicates, volume, notifications, fixed values, data class) behind "more settings" with defaults |
| 7 | Look | The overall design does not match the rest of papaia | The designs use the tokens, shell and components of the papaia console (light and dark) |

## Feedback on the clickable designs (round 2)

Recorded on 2026-11-17 after the client clicked through round 2
(`design/m3`, commit 09fa5be). The client asked for the following; the
client overrules the usability reviewer on free positioning.

| # | Topic | Request | Consequence (round 3) |
|---|---|---|---|
| 1 | Where are all flows | A place that lists every flow | "Abläufe" library: folder tree (M2 folder RBAC), search, filters (status, owner, trigger, risk level, shared with me, archived), list and cards, favourites, recently opened; per flow status, last run, health, owner, folder; open, duplicate, move, share, archive |
| 2 | Sharing | Share flows with people | Share dialog for flows and folders with plain-language roles mapped to M2 roles; inherited rights, expiry, chain note; separate sharing for forms (who may fill in); no grant above one's own rights, beyond that the administration decides |
| 3 | Released forms | Where is a form once it is released | "Veröffentlicht" panel in the editor (link, QR code, Studio tile, embed snippet, audience), "Formulare" view, the filled-in form page; form designer in the editor |
| 4 | papaia Studio | Fit very well with Studio | Studio's shell and navigation patterns, an app switcher, released forms as tiles in Studio's catalog and "Meine Apps"; concept in [`studio-integration.md`](studio-integration.md) |
| 5 | Logo and design | papaia logo instead of a "T", "by Fidonis" under the name in the sidebar | papaia mark, wordmark "papaia Flow" with "by Fidonis", Manrope and IBM Plex Sans, navy and gold; branding configurable per installation |
| 6 | Canvas | Move boxes freely; sticky notes | Free positions, notes and frames as layout metadata outside the logic; [`adr-draft-free-layout.md`](adr-draft-free-layout.md) |
| 7 | Settings | Mailbox and everything one would want in an enterprise | Mailbox enterprise settings first, then power settings for every block, behind "Weitere Einstellungen" and "fx" |
| 8 | Usability | Further expert reviews, run independently by the contractor | The designs are prepared for independent reviews and persona walkthroughs (tour in `design/m3/README.md`) |

## Decisions for round 4

Recorded on 2026-11-17 together with the round-4 order, after three
independent reviews of round 3 ([`usability-review-r3.md`](usability-review-r3.md)).

| # | Topic | Decision | Consequence |
|---|---|---|---|
| 1 | Attribution of the canvas library | Stays visible, as ADR 0003 records | The designs no longer hide it; the test no longer allows the warning about a hidden attribution |
| 2 | Who may grant "prüfen" | Folder owners may grant "prüfen" as well as the administration; nobody approves their own change, administrators included | Share dialog offers "prüfen" to owners of the folder; the separation of duties on `person_id` (SE-12) is unchanged |
| 3 | Branding | Set once in Manager for the whole suite; a product may override it | Flow shows the branding of Manager and offers only an optional override; changes are recorded in the governance chain |

## Decision after trying round 4

Recorded on 2026-11-17. The client tried round 4: "das Verschieben ist wohl
sehr fehleranfällig, bau das wieder aus".

| # | Topic | Decision | Consequence |
|---|---|---|---|
| 4 | Free positioning on the canvas | Removed again; reverses round-2 request 6 | No free drag, no stored positions, no "Neu anordnen", no Alt+arrow positioning, no frames. Kept: computed layout with direction, density, collapse, overview map and fit view; structural move via "⋯ › Verschieben" (a behaviour change, needs review); dragging new blocks from the catalogue onto "+"; notes attached to a step and placed beside it (cosmetic). [`adr-draft-free-layout.md`](adr-draft-free-layout.md) is rejected |

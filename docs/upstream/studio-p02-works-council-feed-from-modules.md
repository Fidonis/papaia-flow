# STUDIO-P02: Works-council feed takes items from other modules

| | |
|---|---|
| Target | `papaia-studio` @ `6156ed9` |
| Status | draft, not filed |
| IDs | Review panel roadmap item 16; Flow ADR 0073 point 4; Studio ADR 0040 |
| Dependencies | CORE-P01 (`person_id`), SUITE-P02 (one purpose vocabulary) is helpful, not required |
| Patch | follows when the Studio maintainers agree on the design |

## Problem

Studio owns the works-council feed with objection period, deemed consent and
blocking (ADR 0040 there). Flow decides the same purpose categories the same
way (`_works_council_route`), but the works council would have to watch two
places: Studio's feed and Flow's release slot `works_council`.

## Proposal

1. Studio's feed lists Flow's items from `GET /api/v1/works-council/feed`
   (format `papaia.works-council-item/1`, Flow ADR 0073), fetched with the
   member's token exchanged for Flow's audience.
2. An item with `category: allowed` (route `info`) runs Studio's objection
   period. An objection is sent back to Flow as a decision on the release
   (`POST /api/v1/releases/{id}/objection`, to be added in Flow when this is
   agreed); Flow then blocks the release with its kill switch, as for an
   overdue express review.
3. An item with `category: case_by_case` shows the state of Flow's slot
   (`awaiting_decision`, `agreed`, `objected`) and links to Flow with `href`.
   The decision stays in Flow (no one-click decision, as in STUDIO-P01).
4. The feed shows the product (`source`) next to each item. No personal data
   about employees: Flow's summary carries data class, data subjects as
   categories, targets and the run identity only.

## Why not in Flow alone

A second feed with its own deadlines would split the works council's view
and the framework agreement's procedure. One feed, owned by Studio, keeps one
procedure for the whole suite.

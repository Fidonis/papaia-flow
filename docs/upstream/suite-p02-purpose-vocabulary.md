# SUITE-P02: One purpose vocabulary for the suite

| | |
|---|---|
| Target | `papaia-manager` and every module with a works-council route |
| Status | draft, not filed |
| IDs | Flow ADR 0073 "Open"; Studio `presets.py` (`WorksCouncilPolicy`) |
| Dependencies | none |
| Patch | no |

## Problem

The purpose categories of a works-council policy (`allowed`,
`case_by_case`, `forbidden`) live in Studio's preset. Flow reads the same
block from its own file (`FLOW_CODETERMINATION_FILE`). Two files can drift:
a purpose forbidden in Studio could be allowed in Flow.

## Proposal

1. Manager keeps the policy once, in the form of Studio's `works_council`
   block, edited by the administration and shown read-only to the works
   council.
2. Manager renders it into each module's configuration on start (Studio's
   preset, Flow's file), as the core renders other integration files.
3. The floor stays in each module's code (Studio's
   `MANDATORY_FORBIDDEN_PURPOSES`, the same list in Flow); a rendered policy
   without it is refused at start by each module.

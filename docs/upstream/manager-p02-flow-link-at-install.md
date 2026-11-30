# MANAGER-P02: Confirm the Flow link of an add-on in the install dialog

| | |
|---|---|
| Target | `papaia-manager` @ `8853567` (main) |
| Status | draft, not filed |
| IDs | Flow ADR 0122, ADR 0115; CORE-P07 |
| Dependencies | CORE-P07 (`--approve-flow-link`, `--flow-token-file`) |
| Patch | none |

## Problem

The manager installs an add-on as a queued job:
`src/app/routers/api_addons.py` stages the revision and calls
`papaia-ctl addon install <name> --path=<dest>` through `run_addon_verb`,
without a terminal and without further flags. With CORE-P07 the install of
an add-on with a `flow:` section then reports "not approved; stays a
proposal" (no confirmation possible), and the link waits for a second
person in Flow. The owner's decision (ADR 0122) is that the administrator
who installs approves it as part of the installation.

## Proposal

1. **Show the link before the install.** The install dialog reads the
   `flow:` section of the staged manifest and shows events and actions
   (identity, effect, data class, address) with a checkbox "approve the
   Flow link as shown". The text that decides is the one Flow prints after
   it read the copy; the dialog is a preview, the job log shows Flow's
   summary.
2. **Pass the confirmation.** With the box ticked the job adds
   `--approve-flow-link` to `extra_flags`; without it nothing else changes.
3. **A token of the person.** The job needs a token of the installing
   administrator that flow-api accepts (audience of Flow, role
   `flow-admin`). The manager's own session token has the manager's
   audience. Options, to be decided with the core: a token exchange in
   Keycloak from the manager's session to Flow's audience for the length of
   the job, written to a file only the job reads (`--flow-token-file`) and
   deleted after it; or the dialog asks for a token. The manager never
   stores the token beyond the job.
4. **Record.** The manager's audit entry of the install names whether the
   Flow link was approved, stayed a proposal (with Flow's reasons) or was
   not asked.

## Not checked

Read only: the manager was not changed or run. The token path (item 3) is
open.

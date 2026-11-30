# CORE-P07: A directory of the manifests of installed add-ons, and a way in for their events

| | |
|---|---|
| Target | `papaia` (core) at `ac0a76c` (branch `docs/flow-section-in-addon-manifest`, CORE-P06) |
| Status | applied on a local branch, not pushed (`feat/flow-approval-at-install`, commit `866e074`); not filed |
| IDs | Flow ADR 0115, ADR 0118, ADR 0122, OP-108 |
| Dependencies | CORE-P06 |
| Patch | [core-p07-manifests-of-installed-add-ons.patch](core-p07-manifests-of-installed-add-ons.patch) (`tools/lib/flow_link.py`, `tools/lib/cli_addon.py`, `tools/lib/cli.py`, `tools/lib/sh/addon.sh`, `tools/papaia-ctl`, `tools/tests/test_flow_link.py`, `README.md`, `docs/architecture.md`), applies with `git apply` to `ac0a76c` |

## Problem

- Flow reads the section `flow:` of an add-on from `<add-on>/papaia-app.yaml`
  (CORE-P06). The only place where the core keeps that file today is the
  directory of the add-on, next to its environment file with secrets.
  Mounting that directory into flow-control would show Flow the secrets of
  every add-on.
- The add-on of Flow therefore mounts a directory of its own
  (`PAPAIA_FLOW_ADDON_DIR`), and an operator copies each `papaia-app.yaml`
  and the schema files it names there by hand, again after every update of
  an add-on. A forgotten copy leaves an old declaration in force; a removed
  add-on stays linked until someone deletes the copy.
- The owner wants the link of an add-on approved as part of its
  installation (Flow ADR 0122), so the installer has to show what the link
  may do and pass the operator's confirmation to Flow.
- An application posts its signed events to the relay `flow-link-in` of the
  Flow add-on on the shared network. The manifest has no way to say that an
  add-on wants to reach that relay, so the operator joins networks by hand.

## Proposal

1. **`papaia-ctl addon install|start|remove|uninstall` keeps
   `$PAPAIA_CONFIG_DIR/addon-manifests/<name>/`**: the `papaia-app.yaml` of
   the installed version and the regular files below `integration/flow/` of
   the add-on, nothing else. No environment file, no key, no compose file,
   no linked file. `install` and `start` replace the copy; `remove` and
   `uninstall` delete it.
2. **Approval at install.** When the add-on has a `flow:` section and the
   add-on `papaia-flow` is installed and active, `addon install` waits (60
   seconds) until Flow shows the proposal of the installed version (`flow
   link show`), prints events and actions (identity, effect, data class,
   address) and asks for a confirmation; without a terminal only
   `--approve-flow-link` confirms. It then runs `flow link approve <name>
   --at-install --digest <declaration_digest> --addon-version <version>`
   inside the `flow-api` container (`docker exec`, found by the labels
   `de.fidonis.module=papaia-flow`, `de.fidonis.flow.role=api`) with the
   person token of the installing Flow administrator in `FLOW_TOKEN` of the
   call's environment, read from `--flow-token-file=PATH` or
   `PAPAIA_FLOW_TOKEN`. Flow answers whether it approved or why the
   declaration stays a proposal for a second person; both are printed.
   Without Flow, without a token, without a confirmation, or when Flow does
   not answer, the install completes and prints how to approve later.
3. **Modules may mount `addon-manifests` read-only.** The Flow add-on then
   sets `PAPAIA_FLOW_ADDON_DIR` to it; the manual copy goes away.
4. **`networks.join_addons: [papaia-flow]`** in a manifest lets the add-on
   reach `flow-link-in:8446` on the network of the Flow add-on; the key
   exists, only the documented use for events is new (not in the patch).

## What stays with Flow

Reading and validation of every declaration, the policy of who may approve
it (ADR 0122) and the approval by a second person of everything above it;
the receiver with signature, age and repetition checks; quarantine. The core
copies files and prints the declaration as Flow read it; it interprets
nothing of it.

## Effect on Flow

None in the code. Operators set `PAPAIA_FLOW_ADDON_DIR` to
`$PAPAIA_CONFIG_DIR/addon-manifests`. Until the proposal is accepted the
directory `integration/papaia-flow/addons` and the manual copy stay
(docs/operations/links.md).

## Checked

`cd tools && PYTHONPATH=. uv run --extra dev pytest tests/` (1228 passed, 11
skipped), `ruff check lib tests`, `shellcheck --severity=warning` and
`yamllint .` on the branch. Flow and `docker` are stand-ins in the tests; no
core installed an add-on against a running Flow, `docker exec` into
`flow-api` was not run. The manager does not pass the new flags
(MANAGER-P02).

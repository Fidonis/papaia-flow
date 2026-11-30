# MANAGER-P01: Verifier of the federated governance events

| | |
|---|---|
| Target | `papaia-manager` @ `a7f7c56` (main) |
| Status | draft, not filed |
| IDs | Review panel conflict 1, roadmap item 17, decision C1; Flow ADR 0085, ADR 0086 |
| Dependencies | none in the code; operating it needs the products' public keys and a delivery path (below) |
| Patch | [`manager-p01-governance-verifier.patch`](manager-p01-governance-verifier.patch), applies with `git apply` to `a7f7c56` |

## Problem

Each product of the suite keeps its own governance chain (C1). Nobody sees
all of them, and nothing outside a product notices when its chain is
rewritten after it was handed out. The review panel put the verifier into
the Manager, together with a record of every chain's head that is never
pruned.

## Proposal

The products deliver their chain entries and anchors as signed events in
the format `papaia.governance.event/v1`
(`papaia-flow/docs/federation/governance-events-v1.md`). The patch adds one
module and its tests to the Manager:

- `src/app/core/governance_events.py`
  - `verify_events`: offline verification with the products' Ed25519 public
    keys only, by the rules of section 8 of the specification (malformed,
    schema, id, key, signature, conflict per line; gap, link and anchors per
    source). Repeated identical lines are not findings, because delivery is
    at least once. The result is the verified head of every source.
  - `heads.log` under `$PAPAIA_CONFIG_DIR/manager/governance/`: one record per
    moved head, hash-chained like the products' chains, append-only and never
    pruned. A verification starts from the recorded heads, so delivered
    files may be removed after their heads are recorded. A head moves only
    for a source without a finding in that run.
  - `deputies`: the newest state of every suite deputy record
    (`papaia.deputy/v1`) across products, renewals included.
  - `python -m app.core.governance_events verify --config-dir ...`: exit 1
    on a finding or on a damaged record of heads.
- `tests/test_governance_events.py`: 13 tests, self-contained (keys and
  events are made in the test; no product, no network).
- The layout description of the repository: not part of the patch; the
  maintainers list the new module there.

No new dependency: `cryptography` is already one.

Verified on a clone of `main` at `a7f7c56`: `git apply --check` clean;
`uv run --project src ruff check .` (repository root), `uv run mypy .` (in
`src/`) and `uv run mypy ../tests/test_governance_events.py` without
findings; `uv run python -m pytest ../tests/test_governance_events.py`
13 passed.

## Not in the patch

- **Delivery path**: Flow writes its events to `FLOW_FEDERATION_DIR`. The
  add-on bundle delivers them into the volume
  `${PAPAIA_PROJECT}-papaia-flow-federation` (Flow ADR 0099; files `0640`,
  owner and group 10001). The Manager mounts it read-only, for example at
  `.../governance/inbox/flow-<installation>/`, and reads as group 10001.
  The public key comes from the action `federation-key` of the add-on and
  is placed in `.../governance/keys/` by the operator. Mounting the volume
  is a step of the Manager's compose file and is not in this patch.
- **A page and a schedule**: a findings view under the audit pages and a
  periodic run next to the backup scheduler follow once the design of the
  Manager pages for this is agreed. Findings belong in the existing
  notifications (an event "governance finding").
- **Other products**: Studio, Assist and the knowledge map deliver events
  once they map their trails to the format (Studio: STUDIO-P04 step 2).

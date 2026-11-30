# ASSIST-P01: Gate bindings persisted and tied to the Flow run

| | |
|---|---|
| Target | `papaia-assist` @ `33f2cd7` |
| Status | draft, not filed |
| IDs | Review panel roadmap item 3, finding 5; AR-17; SE-93 (context assertion); T-40 |
| Dependencies | None. Must be done before `ASSIST_FLOW_PROVIDER` is turned on. |
| Patch | follows when the Assist maintainers agree on the design |

## Problem

`src/app/services/gate_provider.py` keeps the bindings of `assist/bind@1` in
memory (`GateProvider._bound`, `_used`):

- A restart loses every binding. A run that was approved in Flow can then no
  longer execute. Worse, `_used` is lost as well, so the once-only rule
  depends on the process staying up.
- With more than one replica, a binding made on one replica is unknown on
  the other.
- A binding names the action, the parameter hash, the person, the grant and
  the target. It does not name the Flow run, the step, the release (deployment
  digest) or the context assertion it was made under. `execute` therefore
  cannot check that it is called by the same run and release that made the
  binding. A binding made by one run can be executed by another run that
  knows its id.

The gate is behind a feature flag and not live, so nothing is exposed yet.

## Proposal

1. **Persist** bindings and their use in the Assist database:
   - one row per binding: `id`, `action`, `hash`, `person`, `grant`,
     `target`, `run_id`, `step_id`, `deployment_digest`, `created_at`,
     `expires_at`, `used_at`;
   - `used_at` is set in the same transaction as the call. A unique
     constraint makes a second execution impossible, also across replicas.
2. **Tie a binding to the run.** `bind` takes `run_id`, `step_id` and
   `deployment_digest` from the verified context assertion of the call (Flow
   ADR 0056), never from the parameters. `execute` refuses with
   `ASSIST-PROVIDER-BINDING` when the assertion of the execute call names
   another run or another deployment digest.
3. **Expire** a binding when the approval step in Flow can no longer
   succeed: at the latest at the step's `due` plus the escalation period,
   and at most 30 days.
4. **Turn the flag on only after** the conformance level `context` of Flow's
   provider suite passes against the gate (`enforce` mode, ADR 0056
   amendment).

## Acceptance criteria

- A binding survives a restart of Assist and executes once.
- Two replicas executing the same binding at the same time: one succeeds,
  the other gets `ASSIST-PROVIDER-USED`.
- An execute call with the assertion of another run or another deployment
  digest is refused and sends nothing.
- `flow-providers conformance --level context` passes against the gate.

## Security impact

The approval in Flow covers one run of one release. Without the tie to run
and digest, the gate would execute approved parameters for a run that was
never approved.

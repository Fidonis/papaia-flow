---
adr: 0238
title: A signal may name the run it is for
status: Accepted
date: 2027-01-01
deciders:
  - WilhelmSebastian
tags:
  - signals
  - api
  - suite
  - security
supersedes: []
superseded_by: null
---

# ADR 0238: A signal may name the run it is for

> Extends the signals API of ADR 0095 by one optional field and states what a
> client may send there. Calls without the field stay as they are; the relay
> (ADR 0162, ADR 0232), the retry from the failed step (ADR 0116) and the
> wait deadline (ADR 0107) hold.

## Context

A workflow asks a person something through a provider step, waits with
`wait_signal@1` and goes on when another module of the platform signals that
the answer is there. Three things were missing:

- A signal nobody waits for answers `200` with an empty `woken` and is not
  kept. The sender cannot tell "not yet", because the run is still on its way
  to the wait or is paused, from "never". The answer is stored under the
  idempotency key, so a later try needs another key.
- A signal is addressed by workflow and correlation, not by run or person
  (ADR 0095). A sender that acts for one person needs a narrower address.
- Nothing states what a client of the relay sends on this route.

## Decision

1. **`run_id` is optional** in `POST /api/v1/workflows/{name}/signals`. With
   it the signal is for this run only, and only if the caller started it in
   this workflow; a run that acts as a person has to act as the caller.
2. **The chain counts.** A run continued at its failed step has a new id, and
   the step that asked is not repeated, so the sender knows the old id only.
   The last run that continues the named one stands for it, under the same
   conditions.
3. **Three answers.**

   | Answer | Status | When |
   |---|---|---|
   | `result: delivered` | 200 | the run waited and was woken; `woken` names it |
   | `result: not_waiting_yet` | 409 `FLOW-SIGNAL-NOT-WAITING-YET` | the run is unfinished and does not wait for this signal now: on its way, at another wait, paused by a restriction or an emergency stop, or waiting for a sign-in or a review |
   | `result: gone` | 200 | the run ended, or this wait was answered |

   `not_waiting_yet` is an error because an error is never stored: the same
   key may be used again. The same holds for every refusal of the route, a
   `404` for a workflow the caller cannot see or that is switched off
   included. A wait whose deadline passed is `gone` when the run
   ended with it and `not_waiting_yet` while the run goes on, since the run
   may wait for the same correlation again after a reminder.
4. **`gone` tells nothing about others.** A run that does not exist, one of
   another person or another workflow, one that ended and one whose person was
   revoked answer exactly alike, whether or not there is a workflow of that
   name. The right to start the workflow is checked once a run of the caller
   is found.
5. **A switched-off workflow** finishes the runs it has, so a signal with
   `run_id` still wakes the caller's run. The right to start is then checked
   in the folder of the run. Without `run_id` the answer stays `404`.
6. **What a client may send** stands in one place: `limits` of the route in
   `contract/relay-routes.yaml`, in code `relay_routes.SIGNAL_RULES`, kept the
   same by a test. flow-api applies it by the client of the token (`azp`), so
   it holds for a call past the relay too. `papaia-messenger-gate` sends only
   the signal `messenger_answer`, has to name the run and sends no payload;
   anything else is `403 FLOW-SIGNAL-CLIENT-REFUSED`. Every other client has
   no limit of its own.
7. **Only a wake enters the governance chain.** `gone` and `not_waiting_yet`
   change nothing and can repeat for hours. flow-api answers them from a
   read; they are a line in its log without run, person or correlation. A
   refused client is a refusal like any other.

## Consequences

- A sender keeps what it wants to tell, tries again with the same key after
  `not_waiting_yet` and stops at `gone`.
- `gone` holds for the moment: a person may continue a failed run later, and
  the continued run waits again. A new signal with a new key reaches it.
- A wait that follows a pause starts with its full timeout, as before.
- A workflow that waits twice for one correlation gets `gone` for a second
  signal sent between the two waits once the first was answered. Each question
  needs its own correlation.
- When the run leaves its wait between the read and the wake, flow-control
  answers `not_waiting_yet` and the chain holds the failed request.

## Alternatives considered

- **Keep an early signal until the run waits.** Flow would store content for
  a wait that may never come, with its own retention, erasure and restriction.
  The sender holds the answer anyway.
- **`404` for a run that is not the caller's.** It would differ from a run of
  hers that ended and so tell which runs exist.
- **`run_id` required for every client.** Breaks forms and systems that know
  only their correlation.

## References

- ADR 0095, ADR 0107, ADR 0116, ADR 0162, ADR 0230, ADR 0232
- `contract/relay-routes.yaml`
- Tests: `packages/flow-services/tests/test_signal_run.py`,
  `packages/flow-services/tests/test_module_relay.py`

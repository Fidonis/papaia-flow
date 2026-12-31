---
adr: 0235
title: A person asks for a workflow
status: Proposed
date: 2026-12-31
deciders:
  - WilhelmSebastian
tags:
  - api
  - suite
  - console
  - privacy
supersedes: []
superseded_by: null
---

# ADR 0235: A person asks for a workflow

> Adds requests for workflows to the API, to the relay of ADR 0162 and to the
> console. The rights matrix, the governance chain (ADR 0046) and the
> library (ADR 0156) hold as they are.

## Context

In papaia Studio a person can see which workflows an app uses (ADR 0234),
but when the workflow she needs does not exist, she has no way to say so:
the request ends in a mail or a chat that nobody tracks (issue 290). The
people who build workflows need one place where such requests arrive, and
the person needs to see what became of hers. Studio reaches Flow only
through the relay, as the signed-in person.

## Decision

1. **A request is a record of Flow, not a workflow.** A request holds a
   title (one line, at most 200 characters), a description (at most 4000), the
   app concerned (optional, as the definition keeps an app id) and the origin
   a module of the platform names in `X-Papaia-Origin-Label` ("Studio /
   Einkauf"), taken only from a client of the relay, as for a run (FL-22).
   It is stored in `flow_api.workflow_requests`; flow-control writes it,
   flow-api reads it.
2. **Four states.** `open` on submission; `accepted` (it will be built);
   `declined` with a required reason; `done` when it is linked to the
   workflow that answers it. `open` and `accepted` are undecided: from both
   it can be declined or linked; accepting twice is refused
   (`FLOW-REQUEST-CLOSED`), and so is every decision on a declined or done
   request. Accepting or linking takes an optional note, which the requester
   sees as the reason; a link keeps the note of the acceptance unless a new
   one is given.
3. **Who decides: the realm roles that build workflows, installation-wide.**
   `flow-author`, `flow-deployer` and `flow-admin` see the inbox and decide.
   A request is not yet tied to a folder, so no folder role can decide it;
   a deputy and the check folder play no part. A workflow can only be linked
   when the decider may see it (`view_workflow`); else it is unknown (`404`).
4. **What the requester sees.** `GET /me/workflow-requests` and
   `GET /workflow-requests/{request}` give her own requests with state,
   reason, the times and the linked workflow by name and title, but only
   where she may see that workflow; otherwise `workflow` is `null` and the
   state says `done`. Who decided is not shown to her. The inbox shows the
   requester and the decider by display name of the directory, never a mail
   address. A request of somebody else is `404` to anyone outside the inbox,
   and through the relay a module reads the person's own requests only, even
   when the person may decide in the console.
5. **Routes.** `POST /workflow-requests` (201, `Idempotency-Key` required as
   for every write), `GET /me/workflow-requests`,
   `GET /workflow-requests?state=undecided|all|<state>`,
   `GET /workflow-requests/{request}`,
   `POST /workflow-requests/{request}/decision` with `decision` one of
   `accept`, `decline`, `link`, plus `reason` and `workflow`. Studio's
   gateway gets the three routes of the requester through the relay; the
   inbox and the decision stay in Flow's console. Only a person submits; a
   service account is refused.
6. **Limits.** At most 20 undecided requests per person
   (`FLOW-REQUEST-LIMIT`), checked under an advisory lock per person, so a
   misbehaving client cannot fill the inbox; lists answer at most 200 rows.
   Invalid input is `FLOW-REQUEST-INVALID`.
7. **Audited without the texts.** Each step enters the governance chain in
   the same transaction (`workflow_request.submitted`, `.accepted`,
   `.declined`, `.linked`) with the id, the state, the requester, the app,
   the linked workflow and the origin. Title, description and reason are free
   text a person typed; they stay in the table, so an erasure can remove
   them. The chain keeps that the request existed, with its id and the ids
   of the persons, as it keeps every actor (Art. 17 (3) (b)).
8. **Data protection.** The officer's answer to a request of access lists
   the person's requests (`workflow_requests`); the own export of the
   personal area keeps its published schema, and the person reads her
   requests on the routes above. Erasure deletes the person's requests with
   their texts. The decider's id on a request of somebody else stays, like
   the actor of the chain (Art. 17 (3) (b)).
9. **Console.** `/workflows/requests` belongs to the library and is reached
   from it: the inbox with a filter for decided requests, the three
   decisions (decline and link in the kit's dialog, the workflow chosen from
   the library), and the person's own requests below. A person outside the
   three roles sees her own requests only.

## Consequences

- Studio can offer "ask for a workflow" next to the list of ADR 0234 and
  show the person what became of her request, with the reason.
- The inbox is one list for the installation. With many authors in many
  folders it may grow; a folder or a team of a request is an open point.
- Nobody is notified yet: the inbox counts the open requests, and the
  requester sees the state when she looks. Notifications through the
  notification service of Flow are an open point.
- The console has no form to submit a request; people ask in Studio, and
  every other client can use the API.
- Decided requests stay until the requester is erased; a retention period
  for them is an open point.

## Alternatives considered

- **A request as a draft workflow.** A draft needs a folder, a definition and
  an owner; the person who asks has none of them.
- **Deciding by folder roles.** A request has no folder until someone builds
  it.
- **Texts in the governance chain.** The chain cannot forget; free text of a
  person would stay after her erasure.
- **An issue tracker outside Flow.** A further system to run, and the
  requester's state would not be in the suite.

## References

- Issue 290; ADR 0046 (governance chain), ADR 0156 (library), ADR 0162
  (relay), ADR 0234 (workflows that use an app); FL-22.

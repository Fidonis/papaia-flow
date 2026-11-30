---
adr: 0172
title: The grant page in both deliveries and delegations after a restore
status: Accepted
date: 2026-11-24
deciders:
  - WilhelmSebastian
tags:
  - identity
  - security
  - operations
  - backup
supersedes: []
superseded_by: null
---

# ADR 0172: The grant page in both deliveries and delegations after a restore

> Closes the deployment points left open by ADR 0137 (volume of the key in
> the holder), ADR 0139 (listener, route and catalog target of the grant
> page) and ADR 0160 (`post-restore` with a key nobody used). Adds the same
> to the standalone delivery of ADR 0143.

## Context

The grant page and its callback existed at component level only: no
delivery started the listener, no ingress reached it, flow-control did not
mount the delegation key, and the manifest did not declare the delegation,
so the core's realm sync would remove `offline_access` from `flow-engine`.
The standalone delivery had no delegation key and its restore did not end
the delegations of a backup. The specification wants the grant at the
holder with one fresh sign-in, the sealed material apart from its key, and
every delegation of a restore point invalid until the person grants again
(FL-15, FL-17, FL-43; FLO-29, PLT-17, PLT-58; RE-05, ISB-P05, ISB-P13;
SA-11 and FLO-50-A1 in the wording of Ä-22).

## Decision

1. **Listener in the holder.** In both deliveries flow-control mounts the
   volume `flow-delegation-key` read-only (`FLOW_DELEGATION_KEY_FILE`) and
   serves the grant page on its own TLS port `FLOW_DELEGATION_PORT` (8448).
   flow-control stays off every shared network. Only flow-pki-init (makes
   the key once) and flow-lifecycle (replaces it after a restore) write the
   volume; no other service mounts it, and the sealed material stays in the
   database (`flow-pgdata`), so the key never shares a volume with it.
2. **The way in.** The ingress of both deliveries reaches flow-api only:
   the core's proxy its way in (`integration.nginx`, generation 12, one host
   to one port), the standalone edge its main listener. flow-api passes
   exactly `GET`/`POST /delegation` and `GET /auth/delegation/callback` to
   `FLOW_DELEGATION_UPSTREAM` (`https://flow-control:8448`, verified with the
   issuer of flow-control's certificate) over the network both already
   share (`flow-commands`). Only the headers the page reads go there
   (language, content type, cookie, origin, `Sec-Fetch-Site`, correlation
   id) and only the headers the page answers with come back (location,
   cookies, content type and the hardening headers). The query is bounded
   at 8 KiB, the form at the page's 4 KiB, both refused unread above it;
   another method is `405`; a holder that does not answer is `502`
   (`FLOW-DELEGATION-PAGE-REFUSED`, `FLOW-DELEGATION-PAGE-UNAVAILABLE`). The
   way in of the core's proxy passes the two paths also without the
   console and limits them per client address like `/auth/`. flow-api sees
   the code of the identity provider and the sealed cookie of the pending
   grant, never the offline token: the holder redeems the code with its own
   key and the verifier only it can open.
3. **Manifest.** The entry `flow.runs` declares
   `delegation: {purposes: [flow.run], max_idle_days: 365, max_age_days: 365}`
   (exposes v1), so the realm sync keeps `offline_access` at `flow-engine`
   while Flow is installed and at no other client of Flow. The catalog
   target `flow:delegation` (`/delegation`) stays as it was. The reason of
   `flow-pgdata` names the sealed delegations; `flow-delegation-key` stays
   `backup: exclude`. The lifetime in force reaches the holder as
   `PAPAIA_FLOW_DELEGATION_IDLE_DAYS` / `_MAX_DAYS` (empty: 90 / 180, under
   `kritis` 7 / 30).
4. **The client of the grant.** `flow-engine` takes the code flow with PKCE
   `S256` at exactly `<origin>/auth/delegation/callback`. Standalone,
   `flow-idp setup` sets it from the address of the installation; in the
   stack the redirect is entered at the client like the console's until
   the core's realm sync sets it.
5. **After a restore.** The specification makes every delegation of a
   restore point invalid (RE-05, ISB-P05); the holder therefore does not
   ask the identity provider whether an old sealed token still works, it
   ends them all. In the stack `post-restore` (ADR 0160) now replaces the
   key flow-control uses. Standalone, `flowctl restore` (and the second way
   back of an upgrade) runs the service `flow-lifecycle` (profile
   `actions`, database network only, the key volume only) with
   `post-restore` after the database is loaded and before any service
   starts. The order in the stack keeps a revocation after the backup
   final: `erasure-replay` ends the delegation again with its reason and
   halts the person's runs without the restore mark; `post-restore` marks
   only the runs it halts itself. A new grant releases the marked runs; a
   run halted by a revocation stays halted.

## Consequences

- A grant works in both deliveries without a step by hand standalone; in
  the stack it needs the redirect at `flow-engine` until the core sets it.
- A restore takes no delegation along: persons grant again, and their runs
  halted by the restore continue; nobody else releases them.
- The network signal of `papaia-lifecycle` (`POST /internal/lifecycle`) has
  no key in the manifest contract (exposes v1, `addon_api` 14) and the core
  does not deliver it to add-ons yet; until it does, a lock reaches Flow by
  the directory reconciliation (at most every 300 s) and by the identity
  provider refusing the renewal (`invalid_grant`), as ADR 0137 decided.

## Open

- The core's realm sync sets the redirect of `flow-engine` from the host of
  `integration.nginx`.
- Reading `delegations.idle_days` / `max_days` from the platform catalog
  instead of the two settings, once the holder reloads its limits.

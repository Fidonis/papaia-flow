---
adr: 0178
title: Console sessions are shared between replicas and the frame takes language, appearance and brand from the platform
status: Accepted
date: 2026-11-24
deciders:
  - WilhelmSebastian
tags:
  - console
  - security
  - suite
supersedes: []
superseded_by: null
---

# ADR 0178: Console sessions are shared between replicas and the frame takes language, appearance and brand from the platform

> Amends ADR 0147 (sessions in the memory of flow-api) and ADR 0148 (frame
> choices kept in the session).

## Context

ADR 0147 kept the sessions of the console, the pending sign-ins and the
decisions waiting for their callback in the memory of the flow-api process.
With two replicas behind a load balancer without stickiness the callback of a
sign-in reached the replica that did not start it, and the next page reached
one that did not know the session (FLO-01). ADR 0148 kept the frame's choice
of language and appearance in the session; the platform decided that the core
service `prefs` is the one source for both and that every module writes them
there with the person's own token (PLT-28, architecture D-02, W-17). The
brand's logo next to the platform catalog had no route in the console
(platform services 2.1, FLO-02-A4).

## Decision

1. **Shared state.** Sessions, pending sign-ins, pending decisions, unread
   decision results and used back-channel logout token ids live in
   `flow_api.console_state` (migration 0045); flow-api alone has
   `SELECT, INSERT, UPDATE, DELETE` on it. A process without a database keeps
   the same rows in memory.
2. **Nothing in clear.** A row is found by the SHA-256 of its handle (session
   cookie, `state`, result id, `jti`). Its content is sealed with AES-256-GCM
   under a key derived by HKDF-SHA-256 from a value only the browser holds:
   the session cookie, or the binding cookie of a sign-in. The database alone
   opens nothing; a wrong cookie opens nothing and the row counts as absent.
   `sid` and `sub` are stored as SHA-256 only, for the back-channel logout. No
   new key, secret or volume is needed.
3. **Renewal across replicas.** When a renewal is refused because another
   replica already renewed with the same refresh token, the console takes the
   renewed session from the store instead of ending it. Every row has a
   version; a save names the version it read and is refused when another
   save came first. The console then reads the newest row and lays only its
   own fields onto it (the tokens of a renewal, or the frame's values), so a
   page on one replica never takes back the refresh token another replica
   just rotated, and an older token state never replaces a newer one. A
   waiting sign-in, decision or result is taken by one request only: the
   claim deletes the row only while it is unchanged.
4. **Language and appearance from `prefs`.** With `FLOW_PREFS_URL` the console
   reads `GET /api/v1/preferences/me` at sign-in, again before a page when the
   cookie `pk_ui` names another etag, and writes the frame's forms with
   `PUT /api/v1/preferences/me` and `If-Match`, through the kit's
   `papaia_kit.ui.prefs`. The person's token is exchanged by `flow-console`
   for exactly `papaia-prefs`; one `papaia.audit/1` row per write names the
   field, never the value. A `prefs` that does not answer never stops a page.
   Before a page reads `prefs` the console renews the person's token when it
   is due, so a change made after a long time in another module shows; a
   refused token sets no retry pause, and a session the identity provider
   ended leads to the sign-in. Without the database and `PAPAIA_MODE=suite`
   no audit row could be written: flow-api says so once at start and the
   frame refuses the write (reading stays).
   Without `FLOW_PREFS_URL` (standalone) the choices stay in the session.
5. **Brand from the catalog.** The catalog's `branding` is read on every
   page; `/_kit/brand/logo` serves `brand-logo` next to the catalog only when
   its SHA-256 is `branding.logo_sha256` and it is PNG or SVG without active
   content, under the content policy `sandbox`.

## Consequences

- Positive: any replica serves any request; a restart keeps the sessions; a
  change of language or appearance in another module shows on the next page
  of Flow without a new sign-in (PLT-28-A2, Ä-34); the logo of the Manager's
  brand shows in Flow (FLO-02-A4).
- Negative: every page reads the session from the database; the exchange to
  `papaia-prefs` needs the pairing `flow-console` → `papaia-prefs` in the
  realm of the core (W-17), proven in the joint test.
- Neutral: the session's limits (12 hours, idle time of the identity
  provider, 10,000 sessions) stay as in ADR 0147.

## Addendum 1 (2026-12-30): one renewal of a session at a time

Point 3 let every request renew on its own and took the stored session when
the identity provider refused one of them. That does not hold for a realm that
revokes a refresh token after one use (`revokeRefreshToken`, reuse 0), as the
platform's does: Keycloak answers the second use by ending the session of the
client, so the tokens the first request stored renew nothing any more, and the
console session ends minutes later in the middle of the work (#266).

1. A request that finds the access token due marks the session in the store
   as being renewed. The mark is a save that names the version read, so
   exactly one request gets it, on whichever replica of flow-api. Only that
   request sends the refresh token.
2. Every other request reads the row again until the renewal is stored, and
   goes on with its tokens. It holds no connection of the database meanwhile.
3. The renewal ends after 20 seconds at the latest, the mark after 30. A mark
   past its end means that the process that renewed is gone. Whether its
   refresh token was used is unknown; it is not sent again, and the person
   signs in again.
   A request that is cancelled does not take its renewal with it: the renewal
   runs to its end on its own. An unexpected error ends the session at once.
4. The mark is stored only while a renewal runs, so release 0.3.0 reads every
   session at rest, during an upgrade and after a way back.

The delegation of the runs has no such race: `redeem` renews and stores under
the lock of its row, for every replica of flow-control. The token of a test
run and the exchanged tokens of the console are never renewed.

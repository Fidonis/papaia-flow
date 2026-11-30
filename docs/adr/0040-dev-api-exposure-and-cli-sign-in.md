---
adr: 0040
title: API of the dev stack, CLI sign-in and trigger binding on activation
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - api
  - cli
  - dev
  - security
supersedes: null
superseded_by: null
---

## Context

ADR 0039 serves the REST API from the leader `flow-control`. The dev stack
did not publish it, the CLI only read a token from `FLOW_TOKEN`, and an
activated deployment did not bind its provider triggers, so a file dropped
into the share started nothing. M1 needs an end-to-end run on the dev stack:
sign in, validate, deploy, trigger, observe.

## Decision

1. **Dev exposure.** `flow-control` publishes the API on
   `127.0.0.1:58443` (container port 8444) with a server certificate of the
   Flow service CA for `localhost` and `127.0.0.1`. The public trust bundle
   (service CA and root) lies next to it as `api-ca.pem`; the demo copies it
   to the user's configuration directory. `flow-control` joins the
   non-internal `default` network for the published port and for the JWKS of
   Keycloak. It still joins no provider network (ADR 0038).
2. **Issuer and keys.** Tokens are issued to the host, so the expected
   issuer is `http://localhost:58080/realms/flow-dev`; the keys are fetched
   inside the stack from `http://keycloak:8080/...`. Production uses one
   address for both.
3. **CLI sign-in.** `flow login --user U` uses the password grant of the
   public client `flow-dev-cli` of the dev realm. This grant exists only in
   the dev realm; the sign-in of the CLI in production (device grant) comes
   with M2. Tokens are stored in `$FLOW_CONFIG_DIR/token.json` (default
   `~/.config/papaia-flow`), mode 0600, never in the repository, and renewed
   with the refresh token. `FLOW_TOKEN` still takes precedence. `flow logout`
   deletes the store.
4. **Environment.** The connections a deployment binds come from a JSON
   environment file (`FLOW_ENVIRONMENT`) for the API and the offline CLI. The
   dev stack ships `deploy/compose/dev/flow/environment.json` with
   `dev-files` → `files@1`. Releases and environments proper are M2.
5. **Binding on activation.** Activating a deployment makes every
   `provider/trigger@n` trigger of the definition an active subscription
   `<workflow>.<trigger id>` pointing at the new deployment. An existing
   subscription keeps its position when provider and trigger are unchanged,
   and its epoch rises (fencing of the old lease). Subscriptions the new
   version no longer has are deactivated, not deleted. A draft binds nothing.

## Consequences

- `make dev-demo` runs the whole path against the dev stack in about 20 s
  (`docs/m1/demo.md`).
- The password grant is a dev convenience only and must not be enabled in
  any other realm.
- A trigger id renamed between versions starts a new subscription without a
  position: the provider delivers from its start again. The files provider
  deduplicates by path, mtime and size, so no duplicate effect follows; other
  providers rely on event deduplication (GW-26).

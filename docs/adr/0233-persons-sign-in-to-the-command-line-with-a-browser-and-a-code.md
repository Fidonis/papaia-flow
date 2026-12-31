---
adr: 0233
title: Persons sign in to the command line with a browser and a code
status: Proposed
date: 2026-12-31
deciders:
  - WilhelmSebastian
tags:
  - cli
  - security
  - operations
supersedes: null
superseded_by: null
---

# ADR 0233: Persons sign in to the command line with a browser and a code

> Completes ADR 0040, decision 3 (device grant), with the client of ADR 0129.

## Context

Entering and approving the provider of an add-on and approving its link have
no page in the console. The commands exist, but `flow login` knew only the
password grant of the development client, which no platform has. An
administrator without a checkout could therefore do neither.

## Decision

1. **Device grant.** `flow login` without `--user` uses the device grant
   (RFC 8628) of the public client `flow-cli`, asks for the scope `aud-flow`
   and sends PKCE S256, which the platform asks of every client. It shows the
   address and the code, waits as the identity provider says and stores the
   tokens as before. `--user` stays the password sign-in of the dev stack.
2. **Early refusal.** An access token without the audience `flow` is not
   kept; the command says that the scope is missing at the client. It reads
   the token for this message only. The API checks it.
3. **In the container.** On a platform the command runs in the container
   `flow-api`, which has it, the internal address of the identity provider
   and the API with its CA. The bundle sets `FLOW_IDP_DEVICE_URL`,
   `FLOW_IDP_REVOKE_URL`, `FLOW_API_URL`, `FLOW_API_CA` and
   `FLOW_CONFIG_DIR=/tmp/flow-cli`, a memory file system. No image, port or
   client is added. The documented call stores the sign-in in a folder per
   account of the server, so two administrators do not share one. Before
   entering, approving, refusing or suspending, the command names the person
   it acts for; `flow login` says when it replaces somebody else's sign-in.
4. **Signing out revokes.** `flow logout` revokes the refresh token
   (RFC 7009) and deletes it. Without an answer it is deleted all the same,
   and the command says that the sign-in ends there only with its session.
   A replaced sign-in is revoked too, unless both come from one session,
   which the revocation would end for the new one as well. Where the tokens
   do not say which session they belong to, the command does not revoke and
   says that the old sign-in goes on there. It is a
   revocation and no logout: other clients in the same browser session go on.
   Keycloak ends a session that has no other client left.
5. **Plain words.** `flow provider list|show|register|approve|reject` and
   `flow link list|show|approve|reject|suspend` speak German or English on a
   terminal or with `--output text`. A program gets the JSON it got before.
   `flow provider show` is new. Text of others is printed without control
   characters and shortened, errors included. A step whose effect is not
   known says so.
6. **No new right.** Rights, the four-eyes rule and the audit entries are
   those of the API.

## Consequences

- Both approvals work with documented commands
  (`docs/operations/connect-an-add-on.md`).
- The token of a person lies in the container until `flow logout`, a restart
  or the end of the session. Who may run `docker` on the host can use it in
  that time. That person can already read the keys of flow-api; new is that
  they could act under the name of a person. The page tells persons to sign
  out.
- **Four eyes hold against mistakes and against persons without access to the
  host.** Anybody who can use `docker` there can get around the rule in any
  case, with or without this command. The page asks the second person to work
  under their own account on the server; over a shared screen the window of
  the first person acts, and the page says so.
- An access token that was issued already stays valid after `flow logout`
  until it expires, a few minutes.
- The approval of a provider names no digest, unlike that of a link: an entry
  that is replaced between reading and approving is approved unread. The page
  says to do both directly one after the other; a digest in the decision is
  an issue of its own.
- A code can be sent to somebody to confirm (device code phishing). The
  command and the page say to confirm only one's own code.
- Needs the scope `aud-flow` at `flow-cli`, which the core gives from 1.16.2
  on.

## Alternatives considered

- **An action of the add-on** (`papaia-ctl addon run`) - rejected: an action
  takes no arguments and has no person.
- **A code flow with a local port** - rejected: the command runs on a server
  without a browser.
- **A page in the console** - better for people, larger, and planned
  separately.

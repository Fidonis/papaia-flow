---
adr: 0185
title: Signing secrets of add-on events come from the platform core
status: Accepted
date: 2026-12-13
deciders:
  - marko-boehm
tags:
  - security
  - suite
  - links
supersedes: []
superseded_by: null
---

# ADR 0204: Signing secrets of add-on events come from the platform core

> Amends ADR 0118 (events of add-ons) and ADR 0173 (the module relay runs
> whenever Flow runs). Requirements FLO-44 (installation without manual
> steps); add-on contract generation 23 of the core.

## Context

An add-on posts signed events to flow-ingress through the relay
`flow-link-in` (ADR 0118). The secret of a link had to be made by hand:
`flow link secret <link> --from-file` on Flow's side, the same value copied
into the add-on's `.env`, and the receiver's address typed there too. The
relay joined only Flow's own networks, so a sender of another add-on had no
route to it at all.

Core 1.13.0 (generation 23) keeps one secret per event entry of a provider
and receiver and renders the receiver's address and the secret into the
sender's bundle and the secret into the receiver's. `events rotate` gives a
new secret with an overlap window; the receiver gets the old one with the
end of the window. Generation 22 lets the sender dock onto the network Flow
offers its modules only while Flow is installed.

## Decision

1. **Flow declares `events.receive`** with the address of its relay
   (`flow-link-in:8446`, plain HTTP as before), the path
   `/links/{entry_slug}/events` (the sender appends the event) and
   `secrets_env: FLOW_EVENT_SECRETS`: one variable with every secret, since
   a Compose service gets only the variables it names.
2. **flow-control reads the secrets from a file.** As every other secret of
   the add-on (FLO-53-A1), `FLOW_EVENT_SECRETS` is no environment value:
   flow-pki-init writes it from the `.env` into
   `/run/flow/event-secrets` of flow-control (0400, replaced on every start)
   and flow-control reads the file again whenever it changes
   (`event_secrets.SecretsFile`; a link or a file others may write is
   refused). For a link named there it checks signatures against that secret
   and, until the window ends, the one before it; the secret
   `flow link secret` stores for that link no longer counts. Links the core
   does not provision keep the stored secret. A malformed item is left out
   with a warning that names its position and link, never its value.
3. **`flow-link-in` joins `flow-modules`** besides its own networks, so a
   sender that docks onto Flow's module network reaches it. The relay holds
   no key and forwards bytes only; flow-ingress refuses every unsigned or
   unknown event as before. Without the profile `flow-links` the module
   relay stays the only member of that network (ADR 0173).
4. **Backward compatible.** A core below generation 23 renders no
   `FLOW_EVENT_SECRETS`; then flow-pki-init writes no file and every link
   works as before with the secret of `flow link secret`. The core's secret
   replaces the stored one only for a link it is delivered for.

## Consequences

- Installing the Paperless add-on with the profile `events` next to Flow
  needs no secret and no address by hand; the link is proposed and approved
  as before.
- A rotated secret reaches flow-control when the add-on starts again
  (flow-pki-init writes the file): start Flow first, then the sender, as
  `papaia-ctl events rotate` prints.
- Under `kritis` the core requires TLS between modules and names the
  receiver with `https` under a name of its certificate. The manifest
  requests a server certificate of the suite PKI for `flow-link-in`; the
  relay stays a byte relay without a key, and flow-ingress serves the
  listener with that certificate under `kritis` only (plain HTTP in
  `standard`, where the core writes `http`), so TLS ends at the receiver
  that checks the signature.
- Requires core 1.13.0 (`requires.addon_api: [23]`).

## Addendum (2026-12-24): the receiver runs whenever Flow runs

The relay `flow-link-in` sat in the compose profile `flow-links`. Neither the
bundle nor an installation by the core enables a compose profile of an add-on
on its own, so the receiver whose address the core hands to senders did not
run, and decision 1 and 3 had no effect in an installation. The relay of the
add-on has no profile any more: it runs whenever Flow runs, and it is a member
of `flow-modules` beside the module relay. The relay holds no key and needs no
file; without a sender flow-ingress refuses every event as before. The
development stack keeps the profile. This replaces the last sentence of
decision 3.

The relay connects to flow-ingress at a fixed address: their network,
`flow-link-ingress`, has the range `<base>.62.0/24` of
`PAPAIA_FLOW_SUBNET_BASE`, and flow-ingress `<base>.62.10` in it. The network
has no name of its own, since the core attaches services to the named networks
of the relay (decision 15 of the core's ADR 0048).

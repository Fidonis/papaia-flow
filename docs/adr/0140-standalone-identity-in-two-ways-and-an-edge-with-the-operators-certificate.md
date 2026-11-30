---
adr: 0140
title: Standalone identity in two ways and an edge with the operator's certificate
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - deployment
  - standalone
  - identity
  - security
supersedes: []
superseded_by: null
---

# ADR 0140: Standalone identity in two ways and an edge with the operator's certificate

> Extends the delivery of ADR 0138. The generic OIDC code of the core (ADR
> 0109: discovery, claim mapping) is used as it is; the add-on bundle (ADR
> 0074) is unchanged.

## Context

The first delivery (ADR 0138) always started its own identity provider, named
no person who administers Flow, published one port and served a certificate of
the Flow CA only. Operators need to sign in with the provider they already
run, a wrong issuer has to stop the installation before anything starts, plain
http has to lead to https, and the certificate of the operator has to be
exchangeable without a restart. A provider the installer does not manage may
lack token exchange (RFC 8693); Flow then cannot get a token of the person for
a target and must not run the step under another identity.

## Decision

1. **Two identity modes, fixed at the installation.** `--idp=bundled`
   (default) starts the identity provider of the delivery; its services are
   the compose profile `idp-bundled`, and no other service requires them.
   `--idp=external --issuer URL` starts none of them. The mode, the issuer and
   the administrator of an installation are not changed by installing again.
2. **Exactly one administrator, never a default password.** Bundled: the
   realm setup creates the person named with `--admin` (default `flow-admin`)
   when missing, with a random first password of the installation
   (`secrets/secrets.env`, never printed) that has to be changed at the first
   sign-in, and `flowctl` records the id the provider gave the person as the
   first administrator of Flow. A person who exists is left as is. External:
   `--admin` is the id of the person as the issuer names it in a token. The
   smoke test of the bundled mode tries pairs that ship as defaults elsewhere
   at the administration of the provider; each has to be refused.
3. **The issuer is checked before any change.** One container of the Flow
   image, outside the networks of the delivery, reads the discovery document
   (`idp/issuer_check.py`). The installation is refused with exit status 3 and
   a plain sentence, having written nothing, when the issuer does not answer,
   the document is missing or names another issuer, or its token endpoint or
   keys are not https at the address of the issuer.
4. **One way to the external issuer.** `flow-api` and `flow-control` stay on
   internal networks. They reach the issuer through a channel of `flow-egress`
   (ADR 0098) on the internal network `flow-issuer`; its one target is the
   address of the issuer, taken from the environment of `flow-egress`, so a
   service cannot widen it. That is why the endpoints have to be at the
   address of the issuer. With the bundled provider the channel has no target
   and opens no listener.
5. **Without token exchange a step as the person is refused when the workflow
   is checked.** The check of the issuer reads `grant_types_supported`;
   `FLOW_OIDC_TOKEN_EXCHANGE=off` is recorded when the grant of RFC 8693 is
   missing. The core then closes every OIDC resource (`FLOW_OIDC_RESOURCES`)
   for steps of the `caller` section: the plan carries the issue
   `FLOW-IDENTITY-NO-TOKEN-EXCHANGE` with a plain text that names the
   alternative (a connection or a service account), no lock file is built and
   so no deployment exists that could run under another identity. With token
   exchange the same workflow is planned and runs as the person. The setting
   is a fact of the installation, not of an edition: the core reads it in
   `flow-api` and `flow-control` alike.
6. **The edge publishes https and a redirect.** Port 80 (next to https port
   443, otherwise on request) serves nothing and answers every request with a
   redirect to the public address of the installation, which `flowctl` writes
   as a file; the target never follows the `Host` header of a request. TLS
   1.2 and 1.3 only.
7. **The certificate of the operator is put in force by a one-shot.** The
   operator places `config/tls/tls.crt` and `tls.key`; `flowctl edge-reload`
   runs a container of the edge image without a network that lets the server
   read the pair once, hands it to the user of the edge and only then replaces
   the pair in force; the edge reloads. A pair that does not load keeps the
   certificate in force. Without the files the certificate of the Flow CA is
   in force again. Nothing stops, no volume is touched. The key of the
   operator is mounted in that one-shot only and is removed by
   `uninstall --purge`.

## Consequences

- An issuer whose token endpoint or keys live at another address than the
  issuer itself is refused. Opening a second address needs a second channel.
- `FLOW_OIDC_TOKEN_EXCHANGE` is read once at the installation. When the
  provider gains or loses the grant, the operator changes the line.
- With an external issuer Flow reads no directory: roles and groups come with
  the token, and a changed role takes effect at the next sign-in of the
  person. Locking a person who left is the task of the issuer.
- The operator registers the clients at an external issuer; the public key of
  the client of Flow is read from the installation (handbook).
- The smoke test now signs in (and is refused) at the bundled provider; these
  attempts appear there as failed sign-ins.
- Port 80 is taken on the host by an installation on port 443.

## Alternatives considered

- **Open the network of the services to the outside for the issuer** —
  rejected: `flow-control` holds the keys and the owner role of the database
  and would get a route to every address.
- **Refuse the installation when the provider has no token exchange** —
  rejected: workflows under service accounts and over connections need none.
- **Refuse the step only when it runs** — rejected: the author would learn it
  from a failed run instead of the check, and a run would exist.
- **Let the edge read the files of the operator directly** — rejected: the
  key would have to be readable by the user of the edge on the host, and a
  broken pair would be found only when the edge fails to reload.
- **Derive the redirect from the request** — rejected: the `Host` header of
  a request would choose the target.

## References

- ADR 0138 (standalone delivery), ADR 0109 (edition, generic OIDC), ADR 0098
  (channels of flow-egress), ADR 0056 (token exchange), ADR 0092 (sections of
  a `caller` run), ADR 0057 (realm setup)
- RFC 8693 (OAuth 2.0 Token Exchange), OpenID Connect Discovery 1.0
- `editions/standalone/docs/handbuch.md`

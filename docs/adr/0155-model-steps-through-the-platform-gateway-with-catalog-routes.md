---
adr: 0155
title: Model steps go through the platform gateway, with routes from the catalog
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - language-model
  - suite
  - security
supersedes: []
superseded_by: null
---

# ADR 0155: Model steps go through the platform gateway, with routes from the catalog

> Builds on ADR 0083 (release gate and model routes), ADR 0084 (calls and
> budgets), ADR 0111 (gateway over TLS) and ADR 0072 (knowledge lookup).
> Specification FL-32, FL-33; requirements FLO-45, FLO-46, PLT-41;
> architecture M-01 to M-05.

## Context

The worker already called `llm@1` through a chat-completions gateway with a
key from a file (ADR 0084). Three things were still Flow's own:

- the add-on did not wire the worker to the platform's gateway, and the
  manifest declared no model needs, so the core made no key for Flow;
- the model routes (alias, location, highest class) came from Flow's
  environment file, not from the model catalog of the platform;
- an alias without structured output got `response_format: json_schema`
  anyway, and the errors of a model step carried no code of their own.

The knowledge map answers persons only (KMAP-001). The validator refused a
lookup outside a `caller` section, under a code the specification does not
name.

## Decision

1. **Needs and key.** The manifest declares `models.needs` on
   `flow.console`: `papaia-chat` (`chat`) and `papaia-structured` (`chat`,
   `json_schema`), both up to `confidential`. The core makes Flow's key for
   exactly these aliases (`PAPAIA_MODEL_KEY`); flow-pki-init writes it on
   every start into flow-worker's part of the PKI volume
   (`/run/flow/flow-llm.key`). Only flow-worker gets it. (Amended
   2026-11-24: first a Compose secret from the environment; Compose refuses
   such a secret for a read-only service, so the bundle did not start.)
2. **Way to the gateway.** flow-worker stays off the shared network. A socat
   link `flow-model-link` on the shared network and on the internal network
   `flow-model` answers there as `litellm`, as `flow-idp-link` does for
   Keycloak. `FLOW_LLM_GATEWAY_URL` defaults to `http://litellm:4000/v1`;
   empty switches model steps off; under `kritis` the operator names the
   gateway's `https` address (ADR 0111). (Amended 2026-12-27: the platform
   gives its model gateway the neutral name `model-gateway`, add-on contract
   generation 32. The add-on attaches `model-gateway`, the link forwards to
   `model-gateway:4000` and answers under that name on `flow-model`, and
   `FLOW_LLM_GATEWAY_URL` defaults to `http://model-gateway:4000/v1`. The
   manifest requires generation 32, so the add-on installs from core 1.16.0
   on. Nothing of the delivery names the gateway product.)
3. **Routes from the catalog.** In the stack the routes are the `models` of
   `services.json`, read with the kit's reader on every use (see "Read
   point" below; amended 2026-11-25: first only when a service started). Every
   service that builds the environment in the stack reads the same file
   from the same read-only mount (`FLOW_PLATFORM_CATALOG`,
   `/etc/flow/platform`): flow-api for the release check and the pinned
   routes of the lock, flow-control for the claim and the drift. So the
   check and the claim see the same route and the same digest. A static
   test derives these services from the code and checks their setting and
   mount. The environment file's `models` apply standalone only. A catalog
   that is not named or cannot be used gives no route; an llm step then
   pins no route and is kept from approval.
   **Location of a catalog alias.** The catalog contract states no location
   of an alias. A platform alias is therefore `local` and a hosted test
   backend (`test_backend`, M-04) `third_country`; the preset of the
   environment file still decides the locations per class. A hosted
   provider behind the core's LiteLLM is not told apart from a model of
   the installation: the core's `max_class` of the alias is the only
   statement on where its data may go, and Flow relies on it. Once the
   contract carries a location, Flow takes it from the catalog.
4. **Class above the alias.** A class above the route's `max_class` is its
   own reason (`model_class`) and code `FLOW-MODEL-CLASS`, at the check of
   the release and at the claim. A location the preset forbids keeps
   `FLOW-REL-MODEL-ROUTE-FORBIDDEN` / `FLOW-LLM-ROUTE-REFUSED`.
5. **Fallback for structured output (M-03).** The claim hands the worker
   how the alias takes a schema (`structured`): `json_schema` when the
   alias has it, else `json_object`, else none. A route without stated
   features keeps `json_schema`. The answer is checked against the schema
   in the worker in every case; a mismatch is `invalid_output` with
   `FLOW-OUTPUT-INVALID`, permanent, and neither text nor data is passed on.
6. **Gateway away.** A refused connection, a connect time-out and a 5xx
   carry `FLOW-MODEL-UNREACHABLE`; the engine repeats by the step's settings
   and the step ends with that code. One call waits at most
   `FLOW_LLM_TIMEOUT_S` (default 30 s, 5 to 600; PLT-41-A6).
7. **Cost unknown.** Without a readable cost header the usage carries
   `cost: null`; the call is stored with an unknown cost, never zero.
8. **Knowledge lookup as a person.** The rule of ADR 0072 stays; its code is
   `FLOW-KNOWLEDGE-NEEDS-PERSON` as the specification names it, and the
   message says that the map answers a person only.
9. **Proof.** A unit test records every kind of request `llm@1` sends in the
   recording format of the kit test model and runs the kit's `model` suite
   against the needs of the manifest.

## Consequences

- **Positive:** Flow uses the platform's key, aliases and classes; a change
  of the alias in the gateway needs no change in Flow; an alias without
  structured output still gives a checked result or a named error.
- **Negative:** under `kritis` the shipped add-on refuses to start the
  worker until the operator names a TLS gateway or switches model steps
  off, because the core's gateway speaks `http` today. This stops every
  step of the worker, not only model steps, and is an exception to the
  rule of ADR 0110 that the shipped defaults pass `kritis`. It fails
  closed and stays until the maintainers decide between two ways out:
  the core's gateway over TLS (`docs/upstream/core-p05-model-gateway-over-tls.md`),
  after which the default is its `https` address; or model steps shipped
  off under `kritis`. The decision will be recorded here.
- **Closed (2026-11-25):** the routes were read only at the start of a
  service, so a class the operator lowered in the catalog was not enforced
  until flow-control and flow-api restarted. See "Read point".

## Read point (addendum 2026-11-25)

The routes of the catalog are read again on every use: flow-api before each
release check (the route pinned in the lock), flow-control at each claim
and for the drift. The kit's reader looks at the file and parses it again
only when its size, modification time or inode changed; one lookup answers
from one reading. A changed, lowered or raised class and a new or withdrawn
alias apply to the next check and claim without a restart.

The kit's reader keeps the last valid version of a file that breaks; Flow
does not use it for routes. While the file is missing, unreadable, invalid
against the schema, lists no `models` or a malformed model, no route is
known: the check pins no route (`FLOW-RELEASE-LLM-ROUTE-UNKNOWN`) and the
claim refuses `model_route_unknown` until a valid catalog is read again. No
route outlives an invalid catalog.

flow-control chains the routes in force (SE-70) when it starts and again at
the first claim after they changed.

## Class of the run at the gateway (addendum 2026-11-25)

The platform's model gateway judges every module request against the class
of its route (second line behind Flow's check at the check and the claim).
A request names its class in the header `x-papaia-data-class`; without it
the gateway takes the class the module declares for the alias in its
manifest, for Flow `confidential`, and refuses Flow's requests on every
route below it.

1. flow-worker sends `x-papaia-data-class` on every request: the
   `spec.data_class` of the deployed workflow, which flow-control hands out
   with the claimed call (the class the claim checked the route against). A
   test-set run sends the class of its workflow, stored with each case. A
   value of the step's configuration or input is never used. A call
   without a class of the scale (exact, lower case) is not sent and ends
   with `invalid_input` and `FLOW-MODEL-CLASS-INVALID`.
2. A refusal of the gateway is read by its code: the header
   `x-papaia-error-code`, else `error.provider_specific_fields.error.code`
   (the pinned gateway sets `error.code` to the status), else `error.code`.
   Only a known code counts. `class_exceeded` ends the step with
   `class_exceeded` and `FLOW-MODEL-CLASS`; `invalid_data_class` with
   `invalid_input` and `FLOW-MODEL-CLASS-INVALID`; `route_class_unknown`
   with `upstream_unavailable` and `FLOW-MODEL-ROUTE-CLASS-UNKNOWN`. All
   three are permanent: the gateway refused before any model call and a
   repeat cannot change its answer. Any other refusal stays
   `gateway_refused`; a 5xx or 429 without such a code is repeated as
   before.
3. The manifest keeps `max_class: confidential` for both aliases: it is the
   highest class Flow sends. The header can only lower a request below it.

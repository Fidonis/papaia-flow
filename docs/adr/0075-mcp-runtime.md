---
adr: 0075
title: MCP runtime — the bridge, provider names and the allow check
status: Accepted
date: 2026-11-18
deciders:
  - WilhelmSebastian
tags:
  - mcp
  - provider
  - release
  - security
supersedes: null
superseded_by: null
---

# ADR 0075: MCP runtime — the bridge, provider names and the allow check

## Context

AR-58 asks that an MCP server works as an action provider without
adaptation. The registry derives its manifest from the tool list; the
administrator adds the effect class and repeatability at approval; without
them, `write` and `at_most_once` apply. T-40 asks that a changed tool list
halts the affected step.

ADR 0072 allowed MCP steps in definitions and releases, but made executing
them conditional: before any call, the worker must check that the resolved
`<server>/<tool>` is one of the step's `allow` entries. Until now no worker
executed `mcp@1`.

Building the runtime exposed three gaps:

1. A workflow names a server as people write it (`KnowledgeMap`, `CRM`). The
   manifest name rule of the contract is `^[a-z][a-z0-9_]{0,63}$`, so no
   registration could carry that name. The release looked the server up
   under its literal name, and the plan used `mcp:<server>`.
2. `unapproved()` checked only step types containing `/`. `mcp@1` has none,
   so an MCP step escaped the T-40 check at the claim.
3. A dynamic step that pins the knowledge map in `allow` escaped the
   caller-only and no-feedback rules of ADR 0072. The validator applied them
   only to literal servers.

## Decision

### 1. Provider name

`provider_name(text)` maps a server or tool name onto the manifest name rule
in one way, everywhere:

- characters are lowercased;
- every character other than `a-z0-9_` becomes `_`;
- a name that does not start with a letter gets the prefix `t_`;
- the result is cut to 64 characters.

The type of a tool is `capability_type(server, tool)` =
`<provider_name(server)>/<provider_name(tool)>@1`. The same rule applies in:

- the release (capabilities and lock file);
- the plan (provider and capability, the kill-switch scopes);
- the claim (approval check and the scope of the step token);
- the worker (the action to call);
- the bridge (manifest and lookup of the live tool).

The bridge keeps its own copy of the function, because a provider imports
only the contract (AR-51). A test in `flow-services` keeps the two copies
equal.

Workflows keep their readable names. `server: KnowledgeMap` reaches the
provider `knowledgemap`.

### 2. Registration (AR-58)

`flow provider mcp-manifest <server> <url> --token-file F` lists the tools
with the administrator's token and derives the manifest:

- one action per tool;
- input and output schema as the server states them;
- effect `write` and repeatability `at_most_once`;
- the title is the description. A description longer than the contract
  allows keeps its head and a digest of the whole text, so every change of
  the description changes the capability hash (SE-11).

Tools whose names collide under the rule are left out and reported. They are
never merged.

The administrator corrects effect and repeatability in the file, registers
it with `flow provider register` and the endpoint of the bridge, and a
second person approves it (SE-96). The token is read from a file and used
once.

### 3. The bridge

`flow-provider-host` with `FLOW_PROVIDER=mcp` serves the approved manifest
(`FLOW_MCP_MANIFEST`) for the server at `FLOW_MCP_URL`. It runs in its own
provider network and reaches the server through `flow-egress`.

The bridge is an OIDC resource. It enforces Flow's context assertion
(ADR 0056) and forwards the run's token to the server. In a `caller` run that
token is the person's token after exchange, with the audience of the server
(`FLOW_OIDC_RESOURCES`). The token is redacted from every answer, like a
connection secret.

For each call the bridge does the following, in order:

1. It checks the input against the required and closed properties of the
   approved schema.
2. It opens an MCP session and lists the tools.
3. It compares the called tool with the approval: title, input schema and
   output schema. A tool that is missing or changed is refused with
   `forbidden` (`tool_changed`), and `tools/call` is never sent. This is
   T-40 at the bridge. At the claim, the registry's drift check halts later
   steps (ADR 0066).
4. It calls the tool.

Error classes follow AR-57:

| Situation | Class |
|---|---|
| Transport error or 5xx before `tools/call` | `retryable` |
| 401, 403, 404, 429 | `auth`, `forbidden`, `not_found`, `rate_limited` |
| Lost answer after `tools/call` was sent | `unknown_outcome` |
| JSON-RPC `-32602`, `-32601` | `invalid_input`, `not_found` |
| Tool result with `isError` | `permanent` |

The bridge passes the conformance levels `core` and `context`.

### 4. The allow check (ADR 0072 condition)

`mcp_refused(type, config)` is true when an `mcp@1` step has `allow` and its
resolved target is not listed there. The comparison uses the provider-name
rule.

- **flow-control** checks at the claim, before any token is issued. A
  refused step halts the run with `unapproved`, and nothing is sent. The
  same place runs `unapproved()` against the effective type
  (`effective_type`), so an MCP step is now checked like any other
  provider capability (gap 2).
- **The worker** checks again before it calls. A refused step fails
  `permanent` with class `unapproved`, and nothing is sent.

### 5. Validator

For a dynamic step, each `allow` entry counts as a target the step may
reach. An entry on the knowledge map is subject to the caller-only rule and
the no-feedback rule (gap 3). Knowledge servers are recognised under their
provider name too.

## Consequences

- **Positive:**
  - MCP servers of the platform (the knowledge map, wiki, document store)
    become providers without code, as AR-58 asks;
  - every call is bound to the approved tool description;
  - an unpinned target is stopped twice, before any traffic.
- **Negative:**
  - Every call costs a session, a tool listing and the call itself. This is
    the price of checking the description at call time.
  - Release capabilities of MCP steps change their spelling, for example
    `tool:paperless/search_documents:read` instead of
    `tool:Paperless/...`. No release with an MCP step exists in any
    installation yet, because none could be registered before this
    decision.
- **Open:**
  - A dev-stack profile with a bridge in front of a real MCP server is
    still to come.
  - The add-on entry for the map's bridge is planned in M4 WP11.

## References

- AR-57, AR-58, AR-60, SE-11, SE-95, SE-96, T-40
- ADR 0056 (context assertion), ADR 0066 (capability approval),
  ADR 0070, ADR 0072
- MCP specification, revision 2025-06-18 (Streamable HTTP transport)

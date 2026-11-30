---
adr: 0025
title: Lock file, capability list and drift in M1
status: Accepted
date: 2026-11-16
deciders:
  - WilhelmSebastian
tags:
  - release
  - security
supersedes: null
superseded_by: null
---

## Context

AR-42 defines the lock file per environment and the deployment digest, AR-12
the capability notation, FA-17 the capability diff, AR-45 drift. Several
details are not fixed by the specification: the meaning of `llm:<model>:data`,
how a connection used for reading and writing appears, how MCP tools are
looked up, and how drift finds the steps to pause before.

## Decision

- Package `packages/flow-release`; the registry type `CapabilityDescriptor` is
  the interface WP7 fills from provider manifests.
- Capability hash: sha256 over the canonical JSON of input, output and
  configuration schema, effect class, repeatability, sorted egress targets and
  description. Version, image digest and conformance report are left out.
- Deployment digest: sha256 over the canonical JSON of
  `{definition: <definition digest>, lock: <lock file>}`. The lock file carries
  the environment name, so approval is bound to one environment.
- Lock file components in M1: capabilities (hash, major version, using steps),
  connections (name and contract, never the endpoint), subflow digests (by
  digest or resolved from workflow and channel), form schema hashes, governed
  variables (value and using steps), resolved model names. Service identity
  roles and map entry text follow in M2 and M4.
- Capability list: `connection:<name>:read` is listed only when the connection
  is not also used to write or send; this matches X1 in part 1.7.
- `llm:<model>:data` when any expression of the step other than `model` reads
  run data (anything but `env`); `llm:<model>` otherwise. The model is a name
  or exactly one environment variable; anything else is rejected.
- MCP tools are registered like provider actions with the MCP server as
  provider and major version 1; their schemas enter the capability hash, which
  covers the "schema hash of the MCP tool" of AR-42.
- Built-in steps without an external effect (`notify`, `artifact.*`, control
  steps) carry no capability of their own.
- Drift: a used capability with another hash or no longer registered, a
  connection with another contract or no longer bound, a governed variable
  with another value. Each drift entry names the using steps, so open runs
  pause only before those steps (AR-45).

## Consequences

- Lock files are stable JSON; diff and drift work on them without the
  definition text.
- The `:data` rule is a proposal for the specification (spec change list).

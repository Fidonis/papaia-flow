---
adr: 0220
title: The deliveries run PostgreSQL from an own image without gosu
status: Accepted
date: 2026-12-26
deciders:
  - WilhelmSebastian
tags:
  - addon
  - standalone
  - images
  - supply-chain
supersedes: null
superseded_by: null
---

# ADR 0220: The deliveries run PostgreSQL from an own image without gosu

## Context

Both deliveries pinned the official image `postgres:18.7`. Two problems came
with it:

1. **The core refuses the digest.** Before a start the core compares every
   image with its signed bill of materials. An image of a repository the bill
   lists passes only with exactly the listed digest of its tag, and the
   operator cannot accept another one. The bill lists `postgres` for other
   add-ons, with one digest per tag. Core 1.15.0 lists another digest of
   `18.7` than Flow pins, so Flow did not install with the image check on.
   Every rebuild of the tag brings this back, unless all add-ons and the core
   move in the same release.
2. **`gosu` keeps old findings.** The helper is a Go program built with an old
   Go release. Its standard library carried 31 critical and high findings with
   a fix, each of them an exception to be renewed and countersigned every 14
   days. The image needs `gosu` only to leave root at the start.

## Decision

1. **An own image.** `ghcr.io/fidonis/papaia-flow-postgres` is built from the
   pinned official image. It removes `gosu`, puts a script in its place that
   refuses a start as root, and sets `USER 999:999`. Server, entrypoint,
   `PGDATA` and every variable stay those of the official image.
2. **Built and signed like the Flow image**: both platforms, repeatable, the
   digest pinned in the deliveries, scanned as an own image, signed with its
   contents list. Its tag is the version of Flow.
3. **No root and no capability** for `flow-db` in both deliveries; the two
   listed deviations go.

## Consequences

- The core judges the image like the one of Flow: by the repository of Flow,
  not by the digest another add-on needs. While the bill of materials does not
  list Flow, `papaia-ctl addon install` asks for `--accept-unlisted-images` for
  both.
- An existing volume of 0.1.0 belongs to 999:999 already and starts as it is.
  Server and C library are the same.
- Flow redistributes PostgreSQL and the Debian packages of the base; the
  notices say so.
- A fix in the base needs a new release of Flow. A finding with a fix in this
  image takes no exception.

## Alternatives

- **Pin the digest the core lists.** It carries a finding in `passwd` that the
  newer digest fixes, and the next rebuild parts the two again.
- **Let the core list Flow's digest.** The bill holds one digest per tag, so
  every add-on with `postgres:18.7` would have to move at once.

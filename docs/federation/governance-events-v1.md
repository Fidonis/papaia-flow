# Federated governance events, version 1

Status: accepted for Flow (ADR 0085, ADR 0086); proposed to the other modules
of the suite (`docs/upstream/manager-p01-governance-verifier.md`,
`docs/upstream/studio-p04-one-deputy-record.md`).

Schema identifier: `papaia.governance.event/v1`. Machine-readable schema:
[`governance-event.v1.schema.json`](../../packages/flow-services/src/papaia_flow_services/documents/governance-event.v1.schema.json).

## 1. Purpose and principles

The client decided on 2026-11-18 (review panel, C1) that the products of the
suite keep their own governance chains. No module writes into the chain of
another. Instead:

- every product hands its chain entries and anchors to a receiver as signed
  events in the one format defined here;
- the receiver is the Manager. It verifies the events offline and records
  the head of every product chain in a chain of its own that is never pruned;
- verification needs the events and the public keys of the products only:
  no database access, no network access to the product.

Terms:

| Term | Meaning |
|---|---|
| product | a module of the suite with its own chain (`flow`, `studio`, `assist`, ...) |
| installation | one deployment of a product with one chain; named by the operator |
| source | the pair (product, installation) |
| entry | one element of the product chain |
| anchor | a signed statement of the product about the head of its chain |
| outbox | the store in the product from which events are delivered |
| receiver | the component that takes delivered events and verifies them (Manager) |

## 2. Canonical JSON

Events are signed over their canonical JSON text:

- UTF-8, no byte order mark, no white space outside strings;
- object members sorted by member name (all member names are ASCII, so the
  order by code point and the order of RFC 8785 agree);
- numbers are integers only; a float is an error;
- strings are escaped as in RFC 8785: `"` and `\` with a backslash; U+0008,
  U+0009, U+000A, U+000C, U+000D as `\b`, `\t`, `\n`, `\f`, `\r`; every other
  code point below U+0020 as `\u00xx` with lower-case hex digits; every other
  code point unescaped.

For the value set of this document the text equals RFC 8785 (JSON
Canonicalization Scheme).

## 3. The product chain

Each product chain follows one rule:

- `hash = sha256(prev_hash || body)`, where `body` is the canonical text of the
  entry in the product and `prev_hash` the hash of the entry before;
- the first entry has `seq = 1` and `prev_hash` of 32 zero bytes;
- `seq` grows by one without gaps.

The body stays in the product. It may name persons in clear text; it never
leaves the product unpseudonymised.

## 4. The event

An event is one entry or one anchor of one source.

| Member | Type | Meaning |
|---|---|---|
| `schema` | string | `papaia.governance.event/v1` |
| `id` | string | `<product>:<installation>:<kind>:<seq>`; see section 5 |
| `source.product` | name | the product |
| `source.installation` | name | the installation, chosen by the operator |
| `source.key_id` | string | `ed25519:` and the first 16 hex digits of sha256 of the raw public key |
| `kind` | `entry` or `anchor` | what the event carries |
| `seq` | integer ≥ 1 | the sequence number of the entry, or the entry an anchor covers |
| `at` | timestamp | time of the entry or of the anchor, UTC, `YYYY-MM-DDTHH:MM:SS[.ffffff]Z` |
| `entry` | object | only for `kind = entry`, see below |
| `deputy` | object | only for an entry about a deputy, see section 9 |
| `anchor` | object | only for `kind = anchor`, see below |

`entry`:

| Member | Meaning |
|---|---|
| `type` | the action of the product, `<object>.<verb>`, lower case, dot-separated |
| `object_kind`, `object` | what was changed; a person as object is pseudonymised |
| `actor` | who changed it: the pseudonym of a person, or a service (`service/<name>`) |
| `detail` | short scalars only: null, boolean, integer, string up to 200 characters, a list of up to 50 such strings; at most 50 members |
| `prev_hash`, `hash` | the link of the entry in the product chain, lower-case hex |

`anchor`:

| Member | Meaning |
|---|---|
| `hash` | the chain hash at `seq` |
| `format` | the message format the product signs its anchors in; Flow: `flow-governance-anchor-v1` |
| `key_id` | the key of the anchor signature |
| `signature` | the product's own anchor signature, base64url without padding |

The anchor message of the format `flow-governance-anchor-v1` is the UTF-8
text `flow-governance-anchor-v1\n<seq>\n<hash>\n<at>`.

### Persons

Persons appear only as pseudonyms `p-` followed by 24 lower-case hex digits:
the first 12 bytes of HMAC-SHA256 under the pseudonym key of the
installation, over the suite person id (`person_id`, ADR 0069). Services and
groups stay readable. Clear names in events are a policy decision with the
works council (SE-61) and are not part of version 1.

Whether two products produce the same pseudonym for the same person depends
on whether they share the pseudonym key. Version 1 does not require it; a
receiver that correlates persons across products needs the products to share
one key.

## 5. Identifiers and idempotence

The `id` is derived from the source and the position in the chain, never
drawn at random. Building the event of the same entry twice gives the same
`id` and, because Ed25519 signatures are deterministic, the same bytes. A
product therefore may fill its outbox again from its chain after a crash
without creating new events, and a receiver deduplicates by `id`.

The same `id` with different bytes is a finding (`conflict`), never a second
version.

## 6. Signature and delivered form

A delivered event is the JSON object

```json
{"event": { ... }, "signature": "<base64url without padding>"}
```

`signature` is Ed25519 over the bytes `papaia-governance-event-v1\n` followed
by the canonical JSON of `event`. The prefix separates these signatures from
every other use of the key; Flow signs its events with its anchor key
(ADR 0085).

Public keys reach the receiver out of band, as PEM files named in the
installation handbook. A key is never taken from an event.

## 7. Delivery

- Each product delivers the events of a source in the order of its outbox.
  The outbox has entries before the anchors that cover them.
- Delivery is at least once. The product advances its delivery position only
  after the transport has confirmed the batch; after a crash it sends the
  batch again.
- Transports of version 1:
  - **directory**: one file per batch, JSON lines (one delivered event per
    line, its canonical text), named `<first>-<last>.jsonl` after the outbox
    positions, written to a temporary name and renamed when complete. A
    receiver reads only `*.jsonl`. The directory can be a shared volume or be
    carried to an installation without a network path;
  - **HTTPS** and **syslog over TLS** are the transports of the SIEM export
    (roadmap 11) and carry the same lines; they follow with that work.
- A product never deletes an event before the delivery position has passed
  it.

## 8. Verification

A receiver verifies offline, with the delivered lines and the public keys.
Per line, in this order:

| Finding | Meaning |
|---|---|
| `malformed` | not JSON, or not of the shape of the schema |
| `schema` | an unknown `schema` value |
| `id` | `id` does not match source, kind and seq |
| `key_unknown` | no public key for `source.key_id` |
| `signature` | the signature does not verify |
| `conflict` | the same `id` was seen with different bytes |

Per source, over the entries in the order of `seq`:

| Finding | Meaning |
|---|---|
| `gap` | an entry is missing between the known head and this entry |
| `link` | `prev_hash` differs from the `hash` of the entry before (or from 32 zero bytes at `seq = 1`) |
| `anchor_hash` | an anchor names a hash that differs from the entry at its `seq` |
| `anchor_signature` | the product's anchor signature does not verify (known formats only) |
| `anchor_format` | the anchor format is unknown; the event signature still binds it |

A receiver keeps for every source the last verified head (`seq`, `hash`) and
the newest anchor. The next verification starts from that head, so pruning
old delivered files on the receiver does not weaken it. The receiver's own
record of heads is append-only and hash-chained in the same way (section 3).

The receiver cannot recompute `hash` from the event, because the body stays
in the product. What it checks is that the product signed a contiguous,
linked sequence, and that no later delivery contradicts an earlier one. A
rewrite in the product after delivery is caught by comparing the product's
own chain with the receiver's heads (Flow: `governance.verify` against the
exported copy).

## 9. The suite deputy record

Deputies follow one rule across the suite (ADR 0086; spec SE-28, P-14):

- a deputy record names exactly one deputy for one principal and one scope;
- a period is at most the **deputy period of the installation**:
  `PAPAIA_DEPUTY_MAX_DAYS`, suite-wide, whole days from 1 to 1095, default
  90 (P-14, ADR 0126); a record keeps its end when the setting is lowered;
- a record is **renewable**: renewing ends the record and names a new one
  for at most the deputy period from the renewal, by the same people who may
  name one; the deputy cannot renew;
- an expired record cannot be renewed; a new one is named, so a lapse stays
  visible;
- naming, renewal and end are entries of the product chain.

An entry about a deputy carries the record as `deputy`:

| Member | Meaning |
|---|---|
| `schema` | `papaia.deputy/v1` |
| `record` | `<product>:<installation>:deputy:<n>` |
| `state` | `named`, `renewed` or `ended` |
| `principal`, `deputy` | pseudonyms |
| `scope` | where the deputy acts, prefixed by the product, e.g. `flow:prod:/finance` or `studio:roles:data_owner` |
| `valid_until` | end of the period |
| `renews` | for `renewed`, the record it replaces; else null |

The period starts at the `at` of the entry. With the records of all products
the receiver shows one deputy view per person.

## 10. Versioning

- The `schema` value names the version. A product sends exactly one version
  per event.
- Version 1 is closed: a member the schema does not list makes the event
  `malformed`. This keeps a receiver from trusting a member it does not
  understand.
- Any change (a new member, a changed meaning, a changed signature rule) is a
  new version (`/v2`). A receiver accepts version 1 for at least one release
  of the suite after version 2 appears.

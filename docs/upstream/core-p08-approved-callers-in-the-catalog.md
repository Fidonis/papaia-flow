# CORE-P08: Approved callers of an entry in the platform catalog

| | |
|---|---|
| Target | `papaia` (core) at `830e6e5` (`releases/1.15.0`) |
| Status | draft, not filed |
| IDs | Flow ADR 0196, ADR 0136, ADR 0056; SE-93; Fidonis/papaia-flow#67 |
| Dependencies | none |
| Patch | no |

## Problem

- A step of a workflow that acts as the person on a tool server of the
  catalog needs a token for the server's audience. Flow asks for one only
  where the installation decided that `flow-engine` may obtain that audience
  (ADR 0196). That decision is the confirmed pairing `flow-engine` →
  audience, which the realm sync applies.
- Flow does not see the pairings. The catalog contract has the field for
  it, `azp` of an entry ("caller clients approved for this audience;
  rendered from approvals, never from manifests"), but the core does not
  render it yet. Without it no catalog entry is a run-token target, and the
  operator has to repeat the pairing in `FLOW_OIDC_RESOURCES`.
- No pairing `flow-engine` → `mcp-qdrant` is proposed, so a workflow cannot
  search a collection as the delegating person.

## Proposal

1. **`catalog render` writes `azp`** for every entry with an `audience`:
   the clients of the pairings with that audience that the realm sync
   counts (confirmed; a self-approved write pairing only while
   `approvals.four_eyes` is off) and assigns, sorted, at most 100 (the
   schema's limit). No entry gets `azp` from a manifest. An audience
   without such a pairing gets no `azp` (absent, not empty).
2. **The catalog follows the pairings.** `pairing approve`, `pairing
   revoke` and the realm sync render the catalog again when the set of
   counted pairings changes, so a module sees a new or revoked pairing
   without an add-on operation. The content hash of an entry changes with
   it; Flow does not bind decisions to that hash (ADR 0136 rule 4), so no
   approval in Flow is lost.
3. **With an external identity provider** no realm is synced; `azp`
   follows the confirmed pairings whose sides are both installed, as the
   allow lists of the add-on audiences do.
4. **Pairing for the knowledge base.** The bill of materials of the suite
   proposes `flow-engine` → `mcp-qdrant`, effect `r`, so that a workflow can
   search a collection as the delegating person. Writing stays out of it.

## Effect on Flow

flow-control reads `azp` of every entry that declares operations and serves
persons; where it names `flow-engine` the link of the entry becomes a target
of run tokens with the entry's audience (ADR 0196). Nothing changes in
Flow's bundle. Until the core renders `azp`, the setting
`FLOW_OIDC_RESOURCES` stays the way, and steps without a target fail with
`FLOW-LINK-NO-RUN-TOKEN` before anything is sent.

## Not checked

No core renders `azp` yet; Flow's side is tested against catalog files that
carry it.

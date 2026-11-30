# papaia-flow-access

Who may do what, as a pure library without I/O (part 3.3):

- realm roles give the capability, folder bindings give the reach; a right
  only arises from both,
- folder tree with depth at most 4 and inheritance downwards; bindings of a
  group, person or service identity to a folder role, separate per
  environment; shared folders need two owners,
- the rights matrix of 3.3 as data (`MATRIX`) and the decision
  `decide(principal, action, target)`,
- the step rights of SE-16 (`evaluate`) with the fixed order of the twelve
  reason codes, first denial wins,
- rights simulation for auditors and administrators (SE-36).

The store on PostgreSQL and the enforcement in the API build on this package.
Decisions: [ADR 0042](../../docs/adr/0042-access-model.md).

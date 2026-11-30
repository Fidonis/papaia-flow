# papaia-flow-release

What gets approved and deployed for a workflow in one environment:

- capability list of a definition in the notation of AR-12
  (`tool:<provider>/<capability>:<effect>`, `connection:<name>:<effect>`,
  `llm:<model>[:data]`, `state:<scope>`),
- capability hash of a provider capability (AR-42),
- lock file per environment and deployment digest
  (hash of definition digest and lock file, AR-42, AR-05),
- capability diff between two deployments, machine readable (FA-17),
- drift detection against the current provider registry (AR-45).

Decisions: [ADR 0025](../../docs/adr/0025-lock-file-and-capability-list.md).

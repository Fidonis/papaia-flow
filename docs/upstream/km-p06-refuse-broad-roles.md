# KM-P06: Refuse service callers with broad roles; blocking manager finding

| | |
|---|---|
| Target | `papaia-knowledge-map` at `f62ec8c` (`f62ec8ca07999cb1bc192b1f4bd80958d56b3979`) |
| Status | draft, not filed |
| IDs | KM-05; SE-85 (finding blocks instead of warning); finding code `service_identity_confidential_reach` |
| Dependencies | KM-P04. Management-service part: papaia-manager (separate proposal there). |
| Patch | None. The patch follows when the map maintainers agree on the design. |

## Problem

- The map has no notion of broad roles: no setting, no check
  (`src/config.py:48-117`). A service principal holding a role such as
  `user` sees every entry that role opens.
- Nothing reports a service principal that reaches a confidential source.
  The handling label exists (`src/mapstore/models.py:88-106`) but is only
  informational.

## Proposal

- New setting `KM_BROAD_ROLES` (comma-separated, default `user`). A
  `service` token holding any of them gets 403 (`broad_role`).
- The admin map view lists, per service principal seen in telemetry or
  configured, the sources it reaches with their `handling.classification`.
  The management service turns "service principal reaches `confidential` or
  `strictly_confidential`" into the blocking finding
  `service_identity_confidential_reach`.

## Acceptance criteria (tests)

- A service token with role `user` gets 403; with a narrow role it is
  accepted.
- A person token with role `user` behaves as today.
- Management-service test: the finding is reported and blocks for a
  service principal with sight of a confidential source.

## Security impact

Stops privilege aggregation through one wide role. The finding makes
confidential reach visible before a workflow is released.

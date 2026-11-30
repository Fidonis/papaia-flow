-- Escalation of a stalled approval slot (SE-28, ADR 0059): a slot that is
-- still open after the escalation period and whose holders have no active
-- deputy is recorded once as a due item for flow-admin. Delivery over a
-- notification channel follows with the notifications of M3/M4.
CREATE TABLE flow_api.release_escalations (
    release_id bigint NOT NULL REFERENCES flow_api.releases (id),
    slot text NOT NULL CHECK (slot IN ('reviewer', 'data_owner', 'dpo')),
    escalated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (release_id, slot)
);

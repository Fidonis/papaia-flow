-- Links of add-ons (ADR 0115, amendment 8): the receiver looks a signed
-- delivery up by its message id before it stores a refused or quarantined
-- row, so a delivery that is sent again within the tolerance of its
-- timestamp leaves one row. The index serves that lookup.
CREATE INDEX link_events_message ON flow_api.link_events (addon, message_id, received_at);

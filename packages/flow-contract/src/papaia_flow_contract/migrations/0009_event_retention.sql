-- GW-34 (ADR 0106): the hourly erasure of event payloads looks only at
-- events whose payload is still there.
CREATE INDEX events_payload_kept ON flow_providers.events (received_at)
    WHERE NOT (envelope ? 'flowerased');

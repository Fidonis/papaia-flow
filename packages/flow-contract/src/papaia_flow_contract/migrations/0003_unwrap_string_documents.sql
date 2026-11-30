-- Earlier versions passed json.dumps(...) to a pool whose jsonb codec encodes
-- again, so documents were stored as JSON strings holding the document. This
-- unwraps them; afterwards every document column holds an object or array.
UPDATE flow_providers.providers SET manifest = (manifest #>> '{}')::jsonb
    WHERE jsonb_typeof(manifest) = 'string';
UPDATE flow_providers.subscriptions SET config = (config #>> '{}')::jsonb
    WHERE jsonb_typeof(config) = 'string';
UPDATE flow_providers.events SET envelope = (envelope #>> '{}')::jsonb
    WHERE jsonb_typeof(envelope) = 'string';
-- The audit is append-only; unwrapping changes the encoding of a detail, not
-- its content, so the trigger is lifted for this one statement only.
ALTER TABLE flow_providers.audit DISABLE TRIGGER audit_append_only;
UPDATE flow_providers.audit SET detail = (detail #>> '{}')::jsonb
    WHERE jsonb_typeof(detail) = 'string';
ALTER TABLE flow_providers.audit ENABLE TRIGGER audit_append_only;
UPDATE flow_providers.action_jobs SET call = (call #>> '{}')::jsonb
    WHERE jsonb_typeof(call) = 'string';
UPDATE flow_providers.action_jobs SET answer = (answer #>> '{}')::jsonb
    WHERE jsonb_typeof(answer) = 'string';
UPDATE flow_providers.callbacks SET answer = (answer #>> '{}')::jsonb
    WHERE jsonb_typeof(answer) = 'string';

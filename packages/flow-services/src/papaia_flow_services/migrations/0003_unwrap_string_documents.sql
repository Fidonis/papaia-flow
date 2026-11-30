-- Unwraps documents stored as JSON strings by earlier versions (double
-- encoding, see flow_providers migration 0003).
UPDATE flow_api.deployments SET lock = (lock #>> '{}')::jsonb
    WHERE jsonb_typeof(lock) = 'string';
UPDATE flow_api.deployments SET capabilities = (capabilities #>> '{}')::jsonb
    WHERE jsonb_typeof(capabilities) = 'string';
UPDATE flow_api.idempotency SET body = (body #>> '{}')::jsonb
    WHERE jsonb_typeof(body) = 'string';
UPDATE flow_api.commands SET answer = (answer #>> '{}')::jsonb
    WHERE jsonb_typeof(answer) = 'string';

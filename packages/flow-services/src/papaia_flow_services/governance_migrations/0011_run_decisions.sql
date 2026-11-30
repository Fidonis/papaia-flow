-- The decisions of approvals for the own audit view (FL-37, FLO-52-A1;
-- ADR 0046, ADR 0132).
--
-- The decision of an approval is a governed command: the chain holds its
-- request and its outcome (approval.decided, object the approval task). The
-- audit view of a standalone installation shows the outcome with the person
-- and the run. This function is the one read access of the API role to the
-- chain: it returns only the outcome entries (phase done or failed) of
-- approval.decided, of one run or of all runs, newest first, and only the
-- named fields. Never the comment digest, the command id or any other
-- detail; never another action. The API role gets EXECUTE on it and keeps no
-- privilege on flow_gov.chain.
--
-- The run of a decision is the run of its task. The task of an erased run is
-- deleted with the run (DS-09); its entries stay in the chain and appear
-- without a run, so a filter on the run no longer finds them.
CREATE FUNCTION flow_gov.run_decisions(p_run_id bigint, p_actors text[], p_max integer)
RETURNS TABLE (
    at timestamptz, actor text, task bigint, run_id bigint, phase text, code text, via text
)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
BEGIN
    IF p_max IS NULL OR p_max < 1 OR p_max > 1000 THEN
        RAISE EXCEPTION 'max is 1 to 1000' USING ERRCODE = '22023';
    END IF;
    RETURN QUERY
    SELECT c.at, e.body->>'actor', k.task, t.run_id, e.body->'detail'->>'phase',
           e.body->'detail'->>'code', e.body->'detail'->>'via'
    FROM flow_gov.chain c
    CROSS JOIN LATERAL (SELECT c.body::jsonb AS body) e
    CROSS JOIN LATERAL (
        SELECT CASE WHEN e.body->>'object' ~ '^[0-9]{1,18}$'
                    THEN (e.body->>'object')::bigint END AS task
    ) k
    LEFT JOIN flow_api.approval_tasks t ON t.id = k.task
    WHERE strpos(c.body, 'approval.decided') > 0
      AND e.body->>'action' = 'approval.decided'
      AND e.body->'detail'->>'phase' IN ('done', 'failed')
      AND (p_run_id IS NULL OR t.run_id = p_run_id)
      AND (p_actors IS NULL OR e.body->>'actor' = ANY (p_actors))
    ORDER BY c.seq DESC
    LIMIT p_max;
END
$$;
REVOKE ALL ON FUNCTION flow_gov.run_decisions(bigint, text[], integer) FROM PUBLIC;

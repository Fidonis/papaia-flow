-- The decisions of approvals in a period, for the own audit view of an
-- auditor (FL-37; ADR 0046, ADR 0132; #66).
--
-- The same outcome entries as flow_gov.run_decisions (0011), the same
-- fields and the same rules, with the period from p_since to p_until (both
-- included; NULL leaves the side open). An auditor asks for one quarter; a
-- filter after the newest p_max entries would miss the older ones. The
-- function of 0011 stays as it is, so a reader of it keeps working.
CREATE FUNCTION flow_gov.run_decisions_between(
    p_run_id bigint, p_actors text[], p_max integer, p_since timestamptz, p_until timestamptz
)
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
      AND (p_since IS NULL OR c.at >= p_since)
      AND (p_until IS NULL OR c.at <= p_until)
    ORDER BY c.seq DESC
    LIMIT p_max;
END
$$;
REVOKE ALL ON FUNCTION
    flow_gov.run_decisions_between(bigint, text[], integer, timestamptz, timestamptz) FROM PUBLIC;

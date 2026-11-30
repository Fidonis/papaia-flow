-- Pseudonymised approval evidence and its retention (SE-57, P-21, GW-33;
-- ADR 0067).
--
-- The person stays in plain text while the installation keeps a duty to
-- retain it; afterwards flow-control replaces person and deputy by their
-- keyed pseudonyms (SE-61) and sets pseudonymised_at. That is the only change
-- the table allows: every other column must stay as it is, and a row is
-- pseudonymised once. A row is deleted only after the retention of GW-33,
-- which flow-control names per transaction in flow_gov.evidence_years
-- (1 to 30 years, P-21). TRUNCATE stays refused.

ALTER TABLE flow_gov.approval_evidence ADD COLUMN pseudonymised_at timestamptz;

CREATE OR REPLACE FUNCTION flow_gov.evidence_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_years int;
BEGIN
    IF TG_OP = 'UPDATE'
        AND OLD.pseudonymised_at IS NULL
        AND NEW.pseudonymised_at IS NOT NULL
        AND NEW.person ~ '^p-[0-9a-f]{24}$'
        AND (NEW.deputy IS NULL OR NEW.deputy ~ '^p-[0-9a-f]{24}$')
        AND (OLD.deputy IS NULL) = (NEW.deputy IS NULL)
        AND (NEW.seq, NEW.business_key, NEW.release_id, NEW.workflow, NEW.folder,
             NEW.environment, NEW.slot, NEW.decision, NEW.deployment_digest,
             NEW.parameter_hash, NEW.risk_level, NEW.decided_at)
          IS NOT DISTINCT FROM
            (OLD.seq, OLD.business_key, OLD.release_id, OLD.workflow, OLD.folder,
             OLD.environment, OLD.slot, OLD.decision, OLD.deployment_digest,
             OLD.parameter_hash, OLD.risk_level, OLD.decided_at)
    THEN
        RETURN NEW;
    END IF;
    IF TG_OP = 'DELETE' THEN
        v_years := nullif(current_setting('flow_gov.evidence_years', true), '')::int;
        IF v_years BETWEEN 1 AND 30
            AND OLD.decided_at < clock_timestamp() - make_interval(years => v_years)
        THEN
            RETURN OLD;
        END IF;
    END IF;
    RAISE EXCEPTION 'approval evidence is immutable' USING ERRCODE = 'FX006';
END
$$;

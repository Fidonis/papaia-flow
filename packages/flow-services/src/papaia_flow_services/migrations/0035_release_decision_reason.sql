-- The reason of a review decision (FL-06, FLO-07-A5; ADR 0163).
--
-- A rejection names its reason; the author sees it at the version. An
-- approval may name one. The text is bounded; it is shown as text only.

ALTER TABLE flow_api.release_decisions
    ADD COLUMN reason text CHECK (reason IS NULL OR char_length(reason) BETWEEN 1 AND 1000);

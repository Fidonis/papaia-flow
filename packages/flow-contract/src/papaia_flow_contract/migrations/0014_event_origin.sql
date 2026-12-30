-- Where an event came from, as of its acceptance (ADR 0230). The id of an
-- event is chosen by its sender; only with its origin does it name one event.
-- provider: the provider of the subscription. The subscription does not answer
-- this later: a new deployment may bind it to another provider.
-- origin: the sender by kind and unreduced name, "provider:<name>",
-- "catalog:<entry id>", "addon:<name>" or "link:<name>". Provider names of
-- links are reduced (a.b, a_b and a-b are all a_b), so they may name several.
-- Events accepted before this migration keep NULL: it is not guessed.
ALTER TABLE flow_providers.events
    ADD COLUMN provider text,
    ADD COLUMN origin text;

-- Search index for Ask's search-first mode: one row per claim and per wiki page, with the text that was embedded
-- (the claim in its subject and page context, or the page's title, summary and lead), its hash so only changed
-- units are re-embedded, and the embedding. Exact search (no vector index) until the table is large.
CREATE TABLE search_unit (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    kind            text NOT NULL CHECK (kind IN ('claim', 'page')),
    ref_id          uuid NOT NULL,                  -- claim.id or topic.id
    workspace_id    text NOT NULL,
    text            text NOT NULL,
    text_hash       text NOT NULL,
    model           text NOT NULL,
    embedding       halfvec(1024) NOT NULL,
    updated_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (kind, ref_id)
);

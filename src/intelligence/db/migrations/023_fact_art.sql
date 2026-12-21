-- A drawing for each fact of the day, made for the fact card (3:1) and kept, like a topic banner, as sanitised SVG
-- or a re-encoded WebP painted by the local image model.
CREATE TABLE fact_art (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    claim_id        uuid NOT NULL REFERENCES claim(id) ON DELETE CASCADE,
    style_key       text NOT NULL,
    renderer        text NOT NULL CHECK (renderer IN ('svg', 'image')),
    svg             text,
    image           bytea,
    image_type      text CHECK (image_type IN ('image/webp')),
    prompt          text,                           -- the prompt Claude wrote for the image model
    brief           text NOT NULL DEFAULT '',
    alt             text NOT NULL DEFAULT '',
    model           text,
    job_id          uuid REFERENCES research_job(id) ON DELETE SET NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT fact_art_has_art CHECK ((renderer = 'svg' AND svg IS NOT NULL) OR (renderer = 'image' AND image IS NOT NULL))
);
CREATE INDEX fact_art_claim_idx ON fact_art (claim_id, created_at DESC);

ALTER TABLE research_job DROP CONSTRAINT research_job_kind_check;
ALTER TABLE research_job ADD CONSTRAINT research_job_kind_check CHECK (kind IN (
    'research', 'maintenance', 'verification', 'skill_author', 'eval_author', 'evaluation', 'skill_apply',
    'reflection', 'wiki_organize', 'topic_article', 'topic_banner', 'ask', 'recheck', 'wiki_rebuild',
    'article_batch', 'ask_eval', 'converse', 'today_facts', 'relabel', 'fact_art'));

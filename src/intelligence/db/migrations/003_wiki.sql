-- Wiki: topics organise reviewed claims into readable pages with generated banners.
-- Articles are written only from reviewed/provisional claims and cite them; they never add facts.

ALTER TABLE research_job DROP CONSTRAINT research_job_kind_check;
ALTER TABLE research_job ADD CONSTRAINT research_job_kind_check CHECK (kind IN (
    'research', 'maintenance', 'verification', 'skill_author', 'eval_author', 'evaluation',
    'skill_apply', 'reflection', 'wiki_organize', 'topic_article', 'topic_banner'));

CREATE TABLE topic (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    text NOT NULL REFERENCES workspace(id),
    slug            text NOT NULL,
    title           text NOT NULL,
    summary         text NOT NULL DEFAULT '',
    parent_id       uuid REFERENCES topic(id) ON DELETE SET NULL,
    kind            text NOT NULL DEFAULT 'topic' CHECK (kind IN ('topic', 'gap')),
    gap_reason      text,                           -- for gaps: why knowledge is missing
    edited_by_owner boolean NOT NULL DEFAULT false, -- organise never renames owner-edited topics
    banner_id       uuid,
    banner_locked   boolean NOT NULL DEFAULT false,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (workspace_id, slug)
);
CREATE INDEX topic_title_trgm_idx ON topic USING gin (title gin_trgm_ops);

CREATE TABLE claim_topic (
    claim_id        uuid NOT NULL REFERENCES claim(id) ON DELETE CASCADE,
    topic_id        uuid NOT NULL REFERENCES topic(id) ON DELETE CASCADE,
    assigned_by     text NOT NULL DEFAULT 'agent' CHECK (assigned_by IN ('agent', 'owner')),
    created_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (claim_id, topic_id)
);

CREATE TABLE topic_article (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    topic_id        uuid NOT NULL REFERENCES topic(id) ON DELETE CASCADE,
    version         int NOT NULL,
    lede            text NOT NULL DEFAULT '',
    body_md         text NOT NULL,                  -- citations as [n] -> claim_version_ids[n]
    open_questions  text[] NOT NULL DEFAULT '{}',
    claim_version_ids uuid[] NOT NULL,              -- the exact claim versions the article was written from
    status          text NOT NULL DEFAULT 'current' CHECK (status IN ('current', 'stale', 'superseded')),
    job_id          uuid REFERENCES research_job(id) ON DELETE SET NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (topic_id, version)
);

CREATE TABLE topic_banner (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    topic_id        uuid NOT NULL REFERENCES topic(id) ON DELETE CASCADE,
    style_key       text NOT NULL,
    renderer        text NOT NULL DEFAULT 'svg' CHECK (renderer IN ('svg', 'image')),
    svg             text,                           -- sanitised SVG (renderer svg)
    brief           text NOT NULL DEFAULT '',       -- the visual brief derived from the topic
    alt             text NOT NULL DEFAULT '',
    model           text,
    job_id          uuid REFERENCES research_job(id) ON DELETE SET NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX topic_banner_topic_idx ON topic_banner (topic_id, created_at DESC);
ALTER TABLE topic ADD CONSTRAINT topic_banner_fk FOREIGN KEY (banner_id) REFERENCES topic_banner(id) ON DELETE SET NULL;

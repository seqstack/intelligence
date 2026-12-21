-- Skills without approval steps. Claude writes them from wiki pages, their tests decide whether they are used,
-- readers find them on the pages and by search, favourites and use rank them, and they retire when their claims go.

ALTER TABLE skill ADD COLUMN origin text NOT NULL DEFAULT 'owner' CHECK (origin IN ('owner', 'auto'));
ALTER TABLE skill ADD COLUMN favorite_at timestamptz;      -- the owner's star; one owner, so a column
ALTER TABLE skill ADD COLUMN retired_at timestamptz;       -- retired skills stay searchable but are never offered
ALTER TABLE skill ADD COLUMN retired_reason text;

-- Pages a skill was written from or chosen for (a skill also belongs to every page holding a claim it depends on).
CREATE TABLE skill_topic (
    skill_id        uuid NOT NULL REFERENCES skill(id) ON DELETE CASCADE,
    topic_id        uuid NOT NULL REFERENCES topic(id) ON DELETE CASCADE,
    reason          text NOT NULL DEFAULT 'written' CHECK (reason IN ('written', 'reused')),
    created_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (skill_id, topic_id)
);
CREATE INDEX skill_topic_topic_idx ON skill_topic (topic_id);

-- When the skill writer last looked at a page: {at, claims, outcome, job_id, skill_id, note}.
-- The page is looked at again only once it has grown by a few claims.
ALTER TABLE topic ADD COLUMN skill_check jsonb;

ALTER TABLE change_decision DROP CONSTRAINT change_decision_decision_check;
ALTER TABLE change_decision ADD CONSTRAINT change_decision_decision_check CHECK (decision IN (
    'created', 'adopted', 'rejected', 'deferred', 'no_change', 'rolled_back', 'withdrawn', 'retired', 'restored'));

CREATE INDEX skill_execution_skill_idx ON skill_execution (skill_id, created_at DESC);

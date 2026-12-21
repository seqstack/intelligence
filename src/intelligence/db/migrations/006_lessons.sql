-- Wiki pages become lessons: a teaching layer on top of the cited article, progress
-- per topic and spaced recall of check-yourself questions.

-- lesson: {level, minutes, prerequisites[topic ids], goals[], idea_md, example{}, mistakes[],
--          questions[{q, answer, claims[int]}], cheatsheet[{label, items[]}]}.
-- Facts in it cite the article's claims as [n]; everything else is explanation.
ALTER TABLE topic_article ADD COLUMN IF NOT EXISTS lesson jsonb;

-- One owner, so progress is per topic.
CREATE TABLE IF NOT EXISTS topic_progress (
    topic_id   uuid PRIMARY KEY REFERENCES topic(id) ON DELETE CASCADE,
    learned_at timestamptz NOT NULL DEFAULT now()
);

-- A question to recall later. The text is copied so a rewritten lesson doesn't change
-- what was asked; items whose question left the lesson are retired.
CREATE TABLE IF NOT EXISTS recall_item (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    topic_id    uuid NOT NULL REFERENCES topic(id) ON DELETE CASCADE,
    question    text NOT NULL,
    answer      text NOT NULL,
    claim_ids   uuid[] NOT NULL DEFAULT '{}',
    step        int NOT NULL DEFAULT 0,
    due_at      timestamptz NOT NULL,
    last_result text CHECK (last_result IN ('got', 'not')),
    reviews     int NOT NULL DEFAULT 0,
    retired     boolean NOT NULL DEFAULT false,
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (topic_id, question)
);
CREATE INDEX IF NOT EXISTS recall_item_due ON recall_item (due_at) WHERE NOT retired;

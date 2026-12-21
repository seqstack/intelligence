-- Open conversations, Save this and Dive deeper (plans/conversations.md).

-- How a conversation answers: only from claims (knowledge) or also from Claude's knowledge and the web (open).
ALTER TABLE ask_thread ADD COLUMN mode text NOT NULL DEFAULT 'knowledge' CHECK (mode IN ('knowledge', 'open'));
ALTER TABLE ask_thread ADD COLUMN web boolean NOT NULL DEFAULT true;
-- The latest brief of the conversation, written when Dive deeper proposes questions; given to the run it starts.
ALTER TABLE ask_thread ADD COLUMN brief text;

-- A saved piece of work from a conversation: a plan, a shortlist, a decision document. Not an encyclopedia page.
CREATE TABLE project (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id  text REFERENCES workspace(id) ON DELETE SET NULL,
    thread_id     uuid REFERENCES ask_thread(id) ON DELETE SET NULL,
    title         text NOT NULL,
    summary       text NOT NULL DEFAULT '',
    body_md       text NOT NULL DEFAULT '',
    edited        boolean NOT NULL DEFAULT false,     -- the owner changed the text; saving again keeps their changes
    facts_sent    text[] NOT NULL DEFAULT '{}',       -- statements already sent to be checked
    check_job_id  uuid REFERENCES research_job(id) ON DELETE SET NULL,
    saved_at      timestamptz NOT NULL DEFAULT now(),
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    deleted_at    timestamptz
);
CREATE UNIQUE INDEX project_one_per_thread ON project (thread_id) WHERE deleted_at IS NULL AND thread_id IS NOT NULL;
CREATE INDEX project_recent_idx ON project (updated_at DESC) WHERE deleted_at IS NULL;

-- The owner's own decisions, preferences and judgements. Not facts about the world: never checked, never claims.
CREATE TABLE owner_note (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id  text REFERENCES workspace(id) ON DELETE SET NULL,
    project_id    uuid REFERENCES project(id) ON DELETE CASCADE,
    thread_id     uuid REFERENCES ask_thread(id) ON DELETE SET NULL,
    kind          text NOT NULL CHECK (kind IN ('decision', 'preference', 'judgement')),
    text          text NOT NULL,
    reason        text NOT NULL DEFAULT '',
    about         text[] NOT NULL DEFAULT '{}',
    created_at    timestamptz NOT NULL DEFAULT now(),
    faded_at      timestamptz                         -- no longer holds; kept, not deleted
);
CREATE INDEX owner_note_live_idx ON owner_note (created_at DESC) WHERE faded_at IS NULL;

-- Save this and Dive deeper record their Claude API calls as jobs of their own kind, so the monthly budget sees them.
ALTER TABLE research_job DROP CONSTRAINT research_job_kind_check;
ALTER TABLE research_job ADD CONSTRAINT research_job_kind_check CHECK (kind IN (
    'research', 'maintenance', 'verification', 'skill_author', 'eval_author', 'evaluation', 'skill_apply',
    'reflection', 'wiki_organize', 'topic_article', 'topic_banner', 'ask', 'recheck', 'wiki_rebuild',
    'article_batch', 'ask_eval', 'converse'));

-- Runs started from a conversation (Save this, Dive deeper) are found by input->>'from_thread'.
CREATE INDEX research_job_from_thread_idx ON research_job ((input->>'from_thread')) WHERE input ? 'from_thread';

ALTER TABLE inbox_item DROP CONSTRAINT inbox_item_kind_check;
ALTER TABLE inbox_item ADD CONSTRAINT inbox_item_kind_check CHECK (kind IN (
    'findings', 'skill_candidate', 'evaluation', 'principle_candidate', 'impact', 'reflection_suggested',
    'reflection', 'consent', 'maintenance', 'job_failed', 'claim_flag', 'report'));

-- Conversations for Ask, claim flags with re-checks, and live output of running agents.

-- Ask conversations: every ask job is one turn; follow-ups keep the thread's subject and claims.
CREATE TABLE ask_thread (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    text REFERENCES workspace(id),
    title           text NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    deleted_at      timestamptz
);
CREATE INDEX ask_thread_recent_idx ON ask_thread (updated_at DESC) WHERE deleted_at IS NULL;

ALTER TABLE research_job ADD COLUMN thread_id uuid REFERENCES ask_thread(id) ON DELETE SET NULL;
CREATE INDEX research_job_thread_idx ON research_job (thread_id, created_at) WHERE thread_id IS NOT NULL;

-- Latest partial output of a running session (throttled snapshot, not a durable event); cleared when the job ends.
ALTER TABLE research_job ADD COLUMN live jsonb;

ALTER TABLE research_job DROP CONSTRAINT research_job_kind_check;
ALTER TABLE research_job ADD CONSTRAINT research_job_kind_check CHECK (kind IN (
    'research', 'maintenance', 'verification', 'skill_author', 'eval_author', 'evaluation',
    'skill_apply', 'reflection', 'wiki_organize', 'topic_article', 'topic_banner', 'ask', 'recheck'));

-- The owner challenges a claim: wrong, doubtful, out of date, or worth researching again.
-- A flag marks the claim wherever it is used until the owner resolves it; a re-check job gives a verdict.
CREATE TABLE claim_flag (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    claim_id        uuid NOT NULL REFERENCES claim(id) ON DELETE CASCADE,
    workspace_id    text NOT NULL REFERENCES workspace(id),
    kind            text NOT NULL CHECK (kind IN ('wrong', 'doubtful', 'outdated', 'research_again')),
    note            text NOT NULL DEFAULT '',
    quote           text NOT NULL DEFAULT '',
    topic_id        uuid REFERENCES topic(id) ON DELETE SET NULL,
    status          text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'checking', 'result_ready', 'resolved')),
    recheck_job_id  uuid REFERENCES research_job(id) ON DELETE SET NULL,
    resolution      text CHECK (resolution IN ('kept', 'revised', 'withdrawn', 'dismissed')),
    resolution_note text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    resolved_at     timestamptz
);
CREATE UNIQUE INDEX claim_flag_one_open ON claim_flag (claim_id) WHERE status <> 'resolved';
CREATE INDEX claim_flag_ws_idx ON claim_flag (workspace_id, status);

ALTER TABLE inbox_item DROP CONSTRAINT inbox_item_kind_check;
ALTER TABLE inbox_item ADD CONSTRAINT inbox_item_kind_check CHECK (kind IN (
    'findings', 'skill_candidate', 'evaluation', 'principle_candidate', 'impact', 'reflection_suggested',
    'reflection', 'consent', 'maintenance', 'job_failed', 'claim_flag'));

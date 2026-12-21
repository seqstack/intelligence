-- Project pages and learning plans (plans/learning-plans.md).

-- What kind of work a project is, and its parts: status (one line), next steps, resources, method, open questions
-- and background. body_md keeps whatever else the work holds.
ALTER TABLE project ADD COLUMN kind text NOT NULL DEFAULT 'plan' CHECK (kind IN ('plan', 'learning'));
ALTER TABLE project ADD COLUMN parts jsonb NOT NULL DEFAULT '{}';

-- The stages of a learning plan. One stage at a time is the current one ('now'). Each stage's encyclopedia pages are
-- researched when it comes close: research_job_id is that run.
CREATE TABLE project_stage (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id       uuid NOT NULL REFERENCES project(id) ON DELETE CASCADE,
    position         int NOT NULL,
    title            text NOT NULL,
    label            text NOT NULL DEFAULT '',          -- its number as the plan names it ("0", "1"…)
    content          text NOT NULL DEFAULT '',
    why              text NOT NULL DEFAULT '',
    covered          text NOT NULL DEFAULT '',          -- what the conversation already taught of it
    optional         boolean NOT NULL DEFAULT false,
    state            text NOT NULL DEFAULT 'later' CHECK (state IN ('later', 'now', 'done')),
    pages            uuid[] NOT NULL DEFAULT '{}',      -- encyclopedia pages picked for it when saved
    research_job_id  uuid REFERENCES research_job(id) ON DELETE SET NULL,
    started_at       timestamptz,
    done_at          timestamptz,
    created_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX project_stage_project_idx ON project_stage (project_id, position);
CREATE UNIQUE INDEX project_stage_one_now ON project_stage (project_id) WHERE state = 'now';

-- A note Save this inferred (from a question, say) rather than heard the owner state. The page asks about it.
ALTER TABLE owner_note ADD COLUMN inferred boolean NOT NULL DEFAULT false;

-- Runs that research a stage are found by input->>'from_project'.
CREATE INDEX research_job_from_project_idx ON research_job ((input->>'from_project')) WHERE input ? 'from_project';

-- Quizzes in a stage's lesson (plans/learning-plans.md): asked for with "Quiz me", answered in the lesson, kept to
-- look back at. The right answers stay here; the page gets a question's answer only once it has been answered (or
-- the quiz finished). A retry is a new quiz of fresh questions on what was missed; the old one stays as it was.
CREATE TABLE quiz (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    thread_id    uuid NOT NULL REFERENCES ask_thread(id) ON DELETE CASCADE,
    stage_id     uuid REFERENCES project_stage(id) ON DELETE SET NULL,
    job_id       uuid REFERENCES research_job(id) ON DELETE SET NULL,   -- the converse job that wrote it
    scope        text NOT NULL DEFAULT 'so_far' CHECK (scope IN ('so_far', 'stage', 'retry')),
    retry_of     uuid REFERENCES quiz(id) ON DELETE SET NULL,
    title        text NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz,
    hidden_at    timestamptz
);
CREATE INDEX quiz_thread_idx ON quiz (thread_id, created_at) WHERE hidden_at IS NULL;
CREATE INDEX quiz_stage_idx ON quiz (stage_id) WHERE hidden_at IS NULL;

-- kind: choice (choices, key.correct = indices), number (key.value, an expression; key.tolerance), formula
-- (key.value in key.variable; key.plus_c for an integral), written (marked by Claude against answer_md).
CREATE TABLE quiz_question (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    quiz_id         uuid NOT NULL REFERENCES quiz(id) ON DELETE CASCADE,
    position        int NOT NULL,
    kind            text NOT NULL CHECK (kind IN ('choice', 'number', 'formula', 'written')),
    prompt          text NOT NULL,
    choices         jsonb NOT NULL DEFAULT '[]',
    key             jsonb NOT NULL DEFAULT '{}',
    answer_md       text NOT NULL DEFAULT '',
    explanation_md  text NOT NULL DEFAULT '',
    claim_ids       uuid[] NOT NULL DEFAULT '{}',
    -- The owner's answer, once given: {"choices": [..]} or {"text": ".."}.
    answer          jsonb,
    result          text CHECK (result IN ('right', 'partly', 'wrong')),
    feedback        text NOT NULL DEFAULT '',
    answered_at     timestamptz,
    mark_job_id     uuid REFERENCES research_job(id) ON DELETE SET NULL,  -- Claude's marking of a written answer
    UNIQUE (quiz_id, position)
);

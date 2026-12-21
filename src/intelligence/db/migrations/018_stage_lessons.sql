-- Stage lessons (plans/learning-plans.md): each stage of a learning plan is taught in its own conversation, on the
-- project page. It knows the plan, the stage and its pages, not the planning conversation.

-- A lesson is a conversation that belongs to one stage. One per stage; it isn't listed with the other conversations.
ALTER TABLE ask_thread ADD COLUMN stage_id uuid REFERENCES project_stage(id) ON DELETE SET NULL;
CREATE UNIQUE INDEX ask_thread_one_lesson ON ask_thread (stage_id) WHERE stage_id IS NOT NULL AND deleted_at IS NULL;

-- What the stage's lesson taught, written when the stage is marked done; later lessons build on it. (covered stays
-- what the planning conversation taught, which Save again rewrites.)
ALTER TABLE project_stage ADD COLUMN learned text NOT NULL DEFAULT '';

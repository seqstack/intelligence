-- Notes the owner adds to a research run while it waits or works. read_at: when the agent had it in front of it.
CREATE TABLE run_note (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id uuid NOT NULL REFERENCES research_job(id) ON DELETE CASCADE,
  text text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  read_at timestamptz
);
CREATE INDEX run_note_job ON run_note (job_id, created_at);

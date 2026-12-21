-- Auto: the research lead decides how many agents a question needs.
ALTER TABLE research_job DROP CONSTRAINT research_job_mode_check;
ALTER TABLE research_job ADD CONSTRAINT research_job_mode_check
    CHECK (mode IS NULL OR mode IN ('auto', 'quick', 'research', 'evidence_review'));

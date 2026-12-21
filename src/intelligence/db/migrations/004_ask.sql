-- Ask: a question answered only from reviewed claims, run inline by the API and recorded as a job
-- (so its cost and session are visible like any other job).
ALTER TABLE research_job DROP CONSTRAINT research_job_kind_check;
ALTER TABLE research_job ADD CONSTRAINT research_job_kind_check CHECK (kind IN (
    'research', 'maintenance', 'verification', 'skill_author', 'eval_author', 'evaluation',
    'skill_apply', 'reflection', 'wiki_organize', 'topic_article', 'topic_banner', 'ask'));

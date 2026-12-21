-- The Today page's facts of the day: once a day Claude picks the most memorable verified claims from a shortlist.
ALTER TABLE research_job DROP CONSTRAINT research_job_kind_check;
ALTER TABLE research_job ADD CONSTRAINT research_job_kind_check CHECK (kind IN (
    'research', 'maintenance', 'verification', 'skill_author', 'eval_author', 'evaluation', 'skill_apply',
    'reflection', 'wiki_organize', 'topic_article', 'topic_banner', 'ask', 'recheck', 'wiki_rebuild',
    'article_batch', 'ask_eval', 'converse', 'today_facts'));

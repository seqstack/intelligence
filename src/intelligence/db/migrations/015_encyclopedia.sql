-- One encyclopedia: pages shared across subjects, typed, with outlines, categories, see-also links and redirects.
-- A page keeps a home subject (workspace_id: where it was first written) but is read from every subject. Subjects
-- are entry points: subject_page lists the pages on a subject's front page and reading path.
--
-- Pages written before the encyclopedia have no type; during the rebuild they stay live beside the new pages, which
-- are drafts until the switch makes them live and the old pages redirects.

ALTER TABLE research_job DROP CONSTRAINT research_job_kind_check;
ALTER TABLE research_job ADD CONSTRAINT research_job_kind_check CHECK (kind IN (
    'research', 'maintenance', 'verification', 'skill_author', 'eval_author', 'evaluation', 'skill_apply',
    'reflection', 'wiki_organize', 'topic_article', 'topic_banner', 'ask', 'recheck', 'wiki_rebuild',
    'article_batch', 'ask_eval'));

-- A finding whose source couldn't be read is checked again later, a few times, before it is given up.
ALTER TABLE finding ADD COLUMN source_retries int NOT NULL DEFAULT 0;

CREATE TABLE page_type (
    key             text PRIMARY KEY,
    name            text NOT NULL,
    extends         text REFERENCES page_type(key) ON UPDATE CASCADE ON DELETE SET NULL,
    purpose         text NOT NULL DEFAULT '',
    infobox         jsonb NOT NULL DEFAULT '[]',   -- fact box fields, in order
    sections        jsonb NOT NULL DEFAULT '[]',   -- default section headings
    blocks          jsonb NOT NULL DEFAULT '[]',   -- learning blocks (see services/encyclopedia.BLOCKS)
    builtin         boolean NOT NULL DEFAULT false,
    edited_by_owner boolean NOT NULL DEFAULT false, -- the organiser never changes an owner-edited type
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);

INSERT INTO page_type (key, name, extends, purpose, infobox, sections, blocks, builtin) VALUES
('overview', 'Overview', NULL, 'A broad subject that other pages sit under ("Wine", "DNA sequencing").',
 '[]', '[]', '["idea", "misconceptions", "questions", "reference_card", "not_yet_checked"]', true),
('concept', 'Concept', NULL, 'An idea, phenomenon or theory.',
 '[]', '["Overview", "How it works", "Evidence", "Debates"]',
 '["idea", "example:case", "misconceptions", "questions", "reference_card", "open_questions", "not_yet_checked"]', true),
('method', 'Method', NULL, 'A procedure, technique or practice.',
 '["Purpose", "Inputs", "Outputs"]', '["Purpose", "How to do it", "Choices and trade-offs"]',
 '["idea", "example:worked", "pitfalls", "questions", "reference_card", "open_questions", "not_yet_checked"]', true),
('place', 'Place', NULL, 'A region or site.',
 '["Location", "Area", "Climate", "Known for"]', '["Geography", "History", "Economy", "Notable places"]',
 '["example:compare", "misconceptions", "questions", "not_yet_checked"]', true),
('organisation', 'Organisation', NULL, 'A company, estate, lab or agency.',
 '["Founded", "Based in", "People", "Size", "Status"]', '["History", "What it does", "Products", "Reception"]',
 '["example:compare", "misconceptions", "questions", "not_yet_checked"]', true),
('person', 'Person', NULL, 'A person.',
 '["Born", "Known for", "Affiliations"]', '["Life", "Work", "Legacy"]',
 '["misconceptions", "questions", "not_yet_checked"]', true),
('product', 'Product', NULL, 'An instrument, device or product.',
 '["Maker", "Launched", "Key specs", "Price"]', '["Design", "Performance", "Adoption"]',
 '["example:compare", "misconceptions", "questions", "not_yet_checked"]', true),
('event', 'Event', NULL, 'A case, merger, breach or ruling.',
 '["Date", "Parties", "Outcome"]', '["Background", "What happened", "Outcome", "Significance"]',
 '["example:case", "misconceptions", "questions", "not_yet_checked"]', true),
('controversy', 'Controversy', NULL, 'An open dispute.',
 '["Positions"]', '["The question", "Positions and evidence", "Where it stands"]',
 '["idea", "misconceptions", "questions", "reference_card", "open_questions", "not_yet_checked"]', true);

ALTER TABLE topic ADD COLUMN type_key text REFERENCES page_type(key) ON UPDATE CASCADE ON DELETE SET NULL;
-- Sections in order: [{"heading": "...", "page_id": "<uuid of the subpage it summarises>" | null}]
ALTER TABLE topic ADD COLUMN outline jsonb NOT NULL DEFAULT '[]';
ALTER TABLE topic ADD COLUMN status text NOT NULL DEFAULT 'live' CHECK (status IN ('draft', 'live', 'redirect'));
ALTER TABLE topic ADD COLUMN redirect_to uuid REFERENCES topic(id) ON DELETE SET NULL;
ALTER TABLE topic ADD COLUMN redirect_reason text;

-- Slugs: encyclopedia pages (typed) are unique across the encyclopedia; older pages and gaps per subject.
ALTER TABLE topic DROP CONSTRAINT topic_workspace_id_slug_key;
CREATE UNIQUE INDEX topic_subject_slug ON topic (workspace_id, slug) WHERE type_key IS NULL;
CREATE UNIQUE INDEX topic_page_slug ON topic (slug) WHERE type_key IS NOT NULL AND status <> 'redirect';
CREATE INDEX topic_redirect_idx ON topic (redirect_to) WHERE redirect_to IS NOT NULL;

-- Which section (a heading of the page's outline) or fact box field a claim informs. NULL: the page in general.
ALTER TABLE claim_topic ADD COLUMN section text;
ALTER TABLE claim_topic ADD COLUMN field text;

CREATE TABLE topic_category (
    topic_id    uuid NOT NULL REFERENCES topic(id) ON DELETE CASCADE,
    category    text NOT NULL,
    PRIMARY KEY (topic_id, category)
);
CREATE INDEX topic_category_idx ON topic_category (category);

CREATE TABLE topic_link (
    from_id     uuid NOT NULL REFERENCES topic(id) ON DELETE CASCADE,
    to_id       uuid NOT NULL REFERENCES topic(id) ON DELETE CASCADE,
    kind        text NOT NULL DEFAULT 'see_also' CHECK (kind IN ('see_also')),
    added_by    text NOT NULL DEFAULT 'agent' CHECK (added_by IN ('agent', 'owner')),
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (from_id, to_id),
    CHECK (from_id <> to_id)
);

-- The pages a subject opens on: its main pages and its reading path, in order.
CREATE TABLE subject_page (
    workspace_id text NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
    topic_id     uuid NOT NULL REFERENCES topic(id) ON DELETE CASCADE,
    role         text NOT NULL DEFAULT 'path' CHECK (role IN ('main', 'path')),
    position     int NOT NULL DEFAULT 0,
    PRIMARY KEY (workspace_id, topic_id)
);

-- Ask's test sets: retrieval items generated from the claims (gold claims known), answer items checked by the owner.
CREATE TABLE ask_eval_item (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    set_name     text NOT NULL CHECK (set_name IN ('retrieval', 'answer')),
    kind         text NOT NULL DEFAULT 'fact',      -- fact, broad, cross_subject, unanswerable, partial, follow_up
    question     text NOT NULL,
    history      jsonb NOT NULL DEFAULT '[]',
    gold_claims  uuid[] NOT NULL DEFAULT '{}',
    hidden_claims uuid[] NOT NULL DEFAULT '{}',     -- for "partly answerable": claims to hide when asking
    expected     text NOT NULL DEFAULT '',          -- for the answer set: what a good answer says
    checked      boolean NOT NULL DEFAULT false,    -- the owner checked the item
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE ask_eval_run (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    set_name    text NOT NULL,
    design      text NOT NULL,                      -- e.g. search:focused, whole, focused, focused+explore
    results     jsonb NOT NULL DEFAULT '{}',
    summary     jsonb NOT NULL DEFAULT '{}',
    created_at  timestamptz NOT NULL DEFAULT now()
);

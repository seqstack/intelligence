-- Phases 1-4: verification, Skill Factory, evaluation, execution, memory, change decisions,
-- reflection, principles (Wisdom), review inbox, domain maintenance.

-- Generalise research_job into the application job table (one row per durable job).
ALTER TABLE research_job DROP CONSTRAINT research_job_mode_check;
ALTER TABLE research_job ALTER COLUMN mode DROP NOT NULL;
ALTER TABLE research_job ADD CONSTRAINT research_job_mode_check
    CHECK (mode IS NULL OR mode IN ('quick', 'research', 'evidence_review'));
ALTER TABLE research_job ADD COLUMN kind text NOT NULL DEFAULT 'research' CHECK (kind IN (
    'research', 'maintenance', 'verification', 'skill_author', 'eval_author', 'evaluation',
    'skill_apply', 'reflection'));
ALTER TABLE research_job ADD COLUMN input jsonb NOT NULL DEFAULT '{}';
ALTER TABLE research_job ADD COLUMN output jsonb;
ALTER TABLE research_job DROP CONSTRAINT research_job_status_check;
ALTER TABLE research_job ADD CONSTRAINT research_job_status_check CHECK (status IN (
    'draft', 'queued', 'running', 'consolidating', 'verifying', 'review_ready', 'completed',
    'published', 'paused', 'cancel_requested', 'cancelled', 'failed'));
CREATE INDEX research_job_kind_idx ON research_job (workspace_id, kind, created_at DESC);

-- Findings: consolidation and independent verification.
ALTER TABLE finding ADD COLUMN duplicate_of uuid REFERENCES finding(id) ON DELETE SET NULL;
ALTER TABLE finding ADD COLUMN verification jsonb;          -- {verdict, note, corrected_statement, job_id, at}
ALTER TABLE finding ADD COLUMN claim_version_id uuid REFERENCES claim_version(id);

-- ---------------------------------------------------------------- Skill Factory
CREATE TABLE skill (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    text NOT NULL REFERENCES workspace(id),
    slug            text NOT NULL,
    name            text NOT NULL,
    capabilities    text[] NOT NULL DEFAULT '{}',
    active_version_id uuid,
    created_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (workspace_id, slug)
);

CREATE TABLE skill_version (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    skill_id        uuid NOT NULL REFERENCES skill(id) ON DELETE CASCADE,
    version         int NOT NULL,
    status          text NOT NULL DEFAULT 'candidate' CHECK (status IN (
                        'candidate', 'approved', 'rejected', 'deprecated')),
    description     text NOT NULL,                 -- discovery metadata (progressive loading)
    instructions    text NOT NULL,                 -- SKILL.md body
    applicability   text NOT NULL DEFAULT '',
    exclusions      text NOT NULL DEFAULT '',
    inputs          text NOT NULL DEFAULT '',
    outputs         text NOT NULL DEFAULT '',
    permitted_tools text[] NOT NULL DEFAULT '{}',
    approved_scope  text,
    content_hash    text NOT NULL,
    parent_version_id uuid REFERENCES skill_version(id),
    author_job_id   uuid REFERENCES research_job(id) ON DELETE SET NULL,
    motivated_by    jsonb NOT NULL DEFAULT '{}',   -- {reflection_ids, memory_ids, finding_ids}
    created_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (skill_id, version)
);
ALTER TABLE skill ADD CONSTRAINT skill_active_version_fk
    FOREIGN KEY (active_version_id) REFERENCES skill_version(id);

-- ---------------------------------------------------------------- Wisdom (experimental)
CREATE TABLE principle (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    text REFERENCES workspace(id),  -- NULL = cross-workspace
    slug            text NOT NULL UNIQUE,
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE principle_version (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    principle_id    uuid NOT NULL REFERENCES principle(id) ON DELETE CASCADE,
    version         int NOT NULL,
    statement       text NOT NULL,
    triggering_conditions text NOT NULL DEFAULT '',
    recommended_judgment text NOT NULL DEFAULT '',
    exceptions      text NOT NULL DEFAULT '',
    rationale       text NOT NULL DEFAULT '',
    evidence        jsonb NOT NULL DEFAULT '{}',   -- refs only; never copied into other workspaces
    status          text NOT NULL DEFAULT 'candidate' CHECK (status IN (
                        'candidate', 'approved', 'limited', 'retired', 'rejected')),
    scope_note      text,
    created_from_reflection uuid,
    created_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (principle_id, version)
);

CREATE TABLE skill_dependency (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    skill_version_id uuid NOT NULL REFERENCES skill_version(id) ON DELETE CASCADE,
    claim_version_id uuid REFERENCES claim_version(id),
    principle_version_id uuid REFERENCES principle_version(id),
    CHECK ((claim_version_id IS NULL) <> (principle_version_id IS NULL))
);

-- ---------------------------------------------------------------- evaluation
CREATE TABLE eval_case (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    text NOT NULL REFERENCES workspace(id),
    capability      text,                          -- library cases attach to skills by capability
    name            text NOT NULL,
    kind            text NOT NULL CHECK (kind IN (
                        'representative', 'negative', 'boundary', 'regression', 'held_out')),
    input           text NOT NULL,
    checks          jsonb NOT NULL DEFAULT '{}',   -- {must_include, must_not_include, rubric}
    pass_threshold  real NOT NULL DEFAULT 0.8,
    critical        boolean NOT NULL DEFAULT false,
    synthetic       boolean NOT NULL DEFAULT true,
    source          text NOT NULL CHECK (source IN ('seed', 'author', 'independent', 'reflection', 'user')),
    source_ref      text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (workspace_id, name)
);

CREATE TABLE skill_case (
    skill_id        uuid NOT NULL REFERENCES skill(id) ON DELETE CASCADE,
    case_id         uuid NOT NULL REFERENCES eval_case(id) ON DELETE CASCADE,
    PRIMARY KEY (skill_id, case_id)
);

CREATE TABLE eval_run (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    text NOT NULL REFERENCES workspace(id),
    job_id          uuid REFERENCES research_job(id) ON DELETE SET NULL,
    subject_type    text NOT NULL CHECK (subject_type IN ('skill_version', 'principle_version')),
    subject_id      uuid NOT NULL,
    skill_id        uuid NOT NULL REFERENCES skill(id),
    content_hash    text,                          -- exact candidate evaluated
    variants        jsonb NOT NULL,                -- [{key,label,skill_version_id,principle_version_ids,memory}]
    trials          int NOT NULL DEFAULT 1,
    status          text NOT NULL DEFAULT 'queued' CHECK (status IN (
                        'queued', 'running', 'completed', 'failed', 'cancelled')),
    summary         jsonb,
    model           text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    finished_at     timestamptz
);
CREATE INDEX eval_run_subject_idx ON eval_run (subject_id, created_at DESC);

CREATE TABLE eval_result (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id          uuid NOT NULL REFERENCES eval_run(id) ON DELETE CASCADE,
    variant         text NOT NULL,
    case_id         uuid NOT NULL REFERENCES eval_case(id) ON DELETE CASCADE,
    trial           int NOT NULL,
    output          text NOT NULL,
    passed          boolean NOT NULL,
    score           real NOT NULL,
    checks          jsonb NOT NULL,
    notional_cost_usd numeric(10, 4),
    created_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, variant, case_id, trial)
);

-- ---------------------------------------------------------------- execution & memory
CREATE TABLE skill_execution (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    text NOT NULL REFERENCES workspace(id),
    skill_id        uuid NOT NULL REFERENCES skill(id),
    skill_version_id uuid NOT NULL REFERENCES skill_version(id),
    job_id          uuid REFERENCES research_job(id) ON DELETE SET NULL,
    input           text NOT NULL,
    output          text,
    model           text,
    cli_version     text,
    content_hash    text NOT NULL,
    dependency_snapshot jsonb NOT NULL DEFAULT '{}',
    context         jsonb NOT NULL DEFAULT '{}',   -- memories/principles supplied
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE feedback (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    execution_id    uuid NOT NULL REFERENCES skill_execution(id) ON DELETE CASCADE,
    verdict         text NOT NULL CHECK (verdict IN ('accepted', 'corrected', 'rejected')),
    rating          int CHECK (rating BETWEEN 1 AND 5),
    correction      text,
    comment         text,
    provenance      text NOT NULL DEFAULT 'user' CHECK (provenance IN ('user', 'synthetic')),
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE experience_memory (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    text NOT NULL REFERENCES workspace(id),
    title           text NOT NULL,
    task_intent     text NOT NULL DEFAULT '',
    context         jsonb NOT NULL DEFAULT '{}',
    observation     text NOT NULL DEFAULT '',
    outcome         text NOT NULL DEFAULT '',
    feedback        text NOT NULL DEFAULT '',
    provenance      text NOT NULL CHECK (provenance IN ('observed', 'user_reported', 'synthetic')),
    skill_version_id uuid REFERENCES skill_version(id),
    execution_id    uuid REFERENCES skill_execution(id) ON DELETE SET NULL,
    source_ref      text,
    superseded_by   uuid REFERENCES experience_memory(id),
    deleted_at      timestamptz,
    created_at      timestamptz NOT NULL DEFAULT now(),
    tsv             tsvector GENERATED ALWAYS AS (to_tsvector('simple',
                        title || ' ' || task_intent || ' ' || observation || ' ' || outcome || ' ' || feedback)) STORED
);
CREATE INDEX experience_memory_tsv_idx ON experience_memory USING gin (tsv);
CREATE INDEX experience_memory_ws_idx ON experience_memory (workspace_id, created_at DESC);

CREATE TABLE change_decision (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    text REFERENCES workspace(id),
    object_type     text NOT NULL CHECK (object_type IN ('skill', 'claim', 'principle')),
    object_id       uuid NOT NULL,
    from_version_id uuid,
    to_version_id   uuid,
    decision        text NOT NULL CHECK (decision IN (
                        'created', 'adopted', 'rejected', 'deferred', 'no_change', 'rolled_back', 'withdrawn')),
    summary         text NOT NULL,
    rationale       text NOT NULL DEFAULT '',
    alternatives    text NOT NULL DEFAULT '',
    evidence        jsonb NOT NULL DEFAULT '{}',   -- {claims, memories, eval_runs, reflections, findings}
    limitations     text NOT NULL DEFAULT '',
    scope           text,
    decided_by      text NOT NULL,
    decided_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX change_decision_object_idx ON change_decision (object_id, decided_at DESC);

CREATE TABLE reflection (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    text NOT NULL REFERENCES workspace(id),
    job_id          uuid REFERENCES research_job(id) ON DELETE SET NULL,
    skill_id        uuid REFERENCES skill(id),
    trigger         text NOT NULL,
    memory_ids      uuid[] NOT NULL DEFAULT '{}',
    assessment      text NOT NULL,
    attribution     text NOT NULL,
    generalizable   boolean,
    detail          jsonb NOT NULL DEFAULT '{}',   -- alternatives, uncertainties, test of conclusion
    recommended_action text NOT NULL,
    proposal        jsonb NOT NULL DEFAULT '{}',   -- instructions, eval cases, principle
    status          text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'acted', 'dismissed')),
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- review inbox & maintenance
CREATE TABLE inbox_item (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    text REFERENCES workspace(id),
    kind            text NOT NULL CHECK (kind IN (
                        'findings', 'skill_candidate', 'evaluation', 'principle_candidate', 'impact',
                        'reflection_suggested', 'reflection', 'consent', 'maintenance', 'job_failed')),
    object_type     text NOT NULL,
    object_id       uuid NOT NULL,
    title           text NOT NULL,
    detail          jsonb NOT NULL DEFAULT '{}',
    status          text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved', 'dismissed')),
    created_at      timestamptz NOT NULL DEFAULT now(),
    resolved_at     timestamptz
);
CREATE UNIQUE INDEX inbox_item_open_uniq ON inbox_item (kind, object_id) WHERE status = 'open';

CREATE TABLE domain_watch (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    text NOT NULL REFERENCES workspace(id),
    query           text NOT NULL,
    cadence_days    int NOT NULL DEFAULT 14 CHECK (cadence_days >= 1),
    enabled         boolean NOT NULL DEFAULT false,  -- scheduled research uses subscription usage
    last_run_at     timestamptz,
    last_job_id     uuid REFERENCES research_job(id) ON DELETE SET NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE worker_heartbeat (
    worker_id       text PRIMARY KEY,
    seen_at         timestamptz NOT NULL DEFAULT now()
);

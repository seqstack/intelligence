-- Phase 1 core: workspaces, durable research jobs and events, rate limits,
-- staged findings, sources, reports, canonical claims (versioned), reviews, audit.
-- Raw research output (finding_*) is kept distinct from canonical knowledge (claim_*).

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- A workspace is a logical scope (design §13.1). Seeds never overwrite user edits.
CREATE TABLE workspace (
    id              text PRIMARY KEY,              -- stable slug, e.g. 'ecommerce-seo'
    name            text NOT NULL,
    kind            text NOT NULL CHECK (kind IN ('scientific', 'technical', 'personal', 'other')),
    description     text NOT NULL DEFAULT '',
    config          jsonb NOT NULL DEFAULT '{}',   -- initial prompt, worker roles, source policy, evaluation plan
    seed_id         text,                          -- set when created by the seed operation
    seed_version    int,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);

-- User-reported historical context: imported only after explicit consent.
CREATE TABLE seed_context (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    text NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
    seed_key        text NOT NULL,
    text            text NOT NULL,
    provenance      text NOT NULL DEFAULT 'user-reported',
    consent         text NOT NULL DEFAULT 'pending' CHECK (consent IN ('pending', 'granted', 'declined')),
    consent_at      timestamptz,
    created_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (workspace_id, seed_key)
);

CREATE TABLE research_job (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    text NOT NULL REFERENCES workspace(id),
    parent_job_id   uuid REFERENCES research_job(id),   -- follow-up / retry lineage
    title           text NOT NULL,
    prompt          text NOT NULL,
    mode            text NOT NULL CHECK (mode IN ('quick', 'research', 'evidence_review')),
    status          text NOT NULL DEFAULT 'queued' CHECK (status IN (
                        'draft', 'queued', 'running', 'consolidating', 'verifying',
                        'review_ready', 'published', 'paused', 'cancel_requested',
                        'cancelled', 'failed')),
    status_reason   text,
    profile         jsonb NOT NULL DEFAULT '{}',        -- resolved runtime profile snapshot
    model           text,
    cli_version     text,
    sdk_version     text,
    session_id      text,
    attempts        int NOT NULL DEFAULT 0,
    max_attempts    int NOT NULL DEFAULT 2,
    run_after       timestamptz NOT NULL DEFAULT now(),
    locked_by       text,
    locked_at       timestamptz,
    heartbeat_at    timestamptz,
    notional_cost_usd numeric(10, 4),
    usage           jsonb,
    result          jsonb,
    created_at      timestamptz NOT NULL DEFAULT now(),
    started_at      timestamptz,
    finished_at     timestamptz
);
CREATE INDEX research_job_queue_idx ON research_job (run_after, created_at) WHERE status = 'queued';
CREATE INDEX research_job_workspace_idx ON research_job (workspace_id, created_at DESC);

-- Normalized runtime events; append-only. NOTIFY drives live UI streams (SSE).
CREATE TABLE job_event (
    id              bigserial PRIMARY KEY,
    job_id          uuid NOT NULL REFERENCES research_job(id) ON DELETE CASCADE,
    seq             int NOT NULL,
    ts              timestamptz NOT NULL,
    type            text NOT NULL,
    agent           text NOT NULL,
    data            jsonb NOT NULL DEFAULT '{}',
    UNIQUE (job_id, seq)
);
CREATE INDEX job_event_type_idx ON job_event (job_id, type);

CREATE FUNCTION notify_job_event() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify('job_event', json_build_object('job_id', NEW.job_id, 'seq', NEW.seq, 'type', NEW.type)::text);
    RETURN NEW;
END $$;
CREATE TRIGGER job_event_notify AFTER INSERT ON job_event FOR EACH ROW EXECUTE FUNCTION notify_job_event();

-- Native Claude Code workers (subagent tasks) observed in a job.
CREATE TABLE agent_task (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id          uuid NOT NULL REFERENCES research_job(id) ON DELETE CASCADE,
    tool_use_id     text NOT NULL,
    task_id         text,
    subagent_type   text,
    description     text,
    status          text NOT NULL DEFAULT 'running',
    usage           jsonb,
    summary         text,
    started_at      timestamptz NOT NULL DEFAULT now(),
    finished_at     timestamptz,
    UNIQUE (job_id, tool_use_id)
);

-- Subscription rate-limit observations (from RateLimitEvent); append-only.
CREATE TABLE rate_limit_snapshot (
    id              bigserial PRIMARY KEY,
    rate_limit_type text NOT NULL,
    status          text NOT NULL,
    utilization     double precision,
    resets_at       timestamptz,
    overage_status  text,
    overage_disabled_reason text,
    decision        text NOT NULL,
    reason          text NOT NULL,
    job_id          uuid REFERENCES research_job(id) ON DELETE SET NULL,
    observed_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX rate_limit_latest_idx ON rate_limit_snapshot (rate_limit_type, observed_at DESC);

CREATE TABLE source (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    text NOT NULL REFERENCES workspace(id),
    url             text NOT NULL,
    canonical_url   text NOT NULL,
    domain          text NOT NULL,
    title           text,
    source_type     text NOT NULL DEFAULT 'unclassified' CHECK (source_type IN (
                        'unclassified', 'primary_documentation', 'peer_reviewed', 'preprint',
                        'independent_study', 'industry_opinion', 'commercial', 'community',
                        'user_reported', 'internal')),
    first_seen_at   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (workspace_id, canonical_url)
);

-- Staged worker output (design §3.6). Not knowledge until reviewed.
CREATE TABLE finding_bundle (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id          uuid NOT NULL REFERENCES research_job(id) ON DELETE CASCADE,
    task_id         text NOT NULL,
    status          text NOT NULL,
    idempotency_key text NOT NULL,
    payload         jsonb NOT NULL,
    open_questions  text[] NOT NULL DEFAULT '{}',
    coverage_gaps   text[] NOT NULL DEFAULT '{}',
    staged_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (job_id, idempotency_key)
);

CREATE TABLE finding (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    bundle_id       uuid NOT NULL REFERENCES finding_bundle(id) ON DELETE CASCADE,
    job_id          uuid NOT NULL REFERENCES research_job(id) ON DELETE CASCADE,
    workspace_id    text NOT NULL REFERENCES workspace(id),
    ordinal         int NOT NULL,
    statement       text NOT NULL,
    scope           jsonb NOT NULL DEFAULT '{}',
    limitations     text[] NOT NULL DEFAULT '{}',
    confidence      text,
    verification_status text NOT NULL,
    review_status   text NOT NULL DEFAULT 'staged' CHECK (review_status IN (
                        'staged', 'accepted', 'rejected', 'deferred')),
    review_note     text,
    UNIQUE (bundle_id, ordinal)
);
CREATE INDEX finding_job_idx ON finding (job_id, review_status);

CREATE TABLE finding_evidence (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    finding_id      uuid NOT NULL REFERENCES finding(id) ON DELETE CASCADE,
    source_id       uuid NOT NULL REFERENCES source(id),
    locator         text NOT NULL,
    relation        text NOT NULL CHECK (relation IN ('supports', 'challenges', 'context')),
    excerpt         text
);

-- Saved research reports are separate from claims; saving approves nothing.
CREATE TABLE report (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id          uuid NOT NULL REFERENCES research_job(id) ON DELETE CASCADE,
    workspace_id    text NOT NULL REFERENCES workspace(id),
    body_md         text NOT NULL,
    edited          boolean NOT NULL DEFAULT false,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);

-- Canonical knowledge: stable identity + immutable versions.
CREATE TABLE claim (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    text NOT NULL REFERENCES workspace(id),
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE claim_version (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    claim_id        uuid NOT NULL REFERENCES claim(id) ON DELETE CASCADE,
    version         int NOT NULL,
    statement       text NOT NULL,
    scope           jsonb NOT NULL DEFAULT '{}',
    limitations     text[] NOT NULL DEFAULT '{}',
    confidence      text,
    status          text NOT NULL CHECK (status IN ('provisional', 'reviewed', 'superseded', 'withdrawn')),
    derived_from_finding_id uuid REFERENCES finding(id),
    change_note     text,
    valid_from      timestamptz NOT NULL DEFAULT now(),
    recorded_at     timestamptz NOT NULL DEFAULT now(),
    embedding       vector,                    -- model-specific; dimension fixed once a model is chosen
    embedding_model text,
    tsv             tsvector GENERATED ALWAYS AS (to_tsvector('simple', statement)) STORED,
    UNIQUE (claim_id, version)
);
CREATE INDEX claim_version_tsv_idx ON claim_version USING gin (tsv);
CREATE INDEX claim_version_trgm_idx ON claim_version USING gin (statement gin_trgm_ops);

CREATE TABLE evidence_link (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    claim_version_id uuid NOT NULL REFERENCES claim_version(id) ON DELETE CASCADE,
    source_id       uuid NOT NULL REFERENCES source(id),
    locator         text NOT NULL,
    relation        text NOT NULL CHECK (relation IN ('supports', 'challenges', 'context')),
    excerpt         text
);

CREATE TABLE review (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    text NOT NULL REFERENCES workspace(id),
    object_type     text NOT NULL,
    object_id       uuid NOT NULL,
    decision        text NOT NULL CHECK (decision IN (
                        'approve', 'reject', 'defer', 'request_revision', 'narrow_scope')),
    rationale       text,
    reviewer        text NOT NULL,
    candidate_hash  text,
    decided_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE audit_event (
    id              bigserial PRIMARY KEY,
    at              timestamptz NOT NULL DEFAULT now(),
    actor           text NOT NULL,
    action          text NOT NULL,
    object_type     text NOT NULL,
    object_id       text NOT NULL,
    details         jsonb NOT NULL DEFAULT '{}'
);

-- Test sets: each item has the prompt variables to send and the answer we expect.
CREATE TABLE eval_datasets (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    team_id     uuid NOT NULL REFERENCES teams (id) ON DELETE CASCADE,
    name        text NOT NULL CHECK (name ~ '^[a-z0-9][a-z0-9_-]{0,63}$'),
    scorer      text NOT NULL CHECK (scorer IN ('exact', 'json_fields', 'llm_judge')),
    judge_model text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (team_id, name)
);

CREATE TABLE eval_items (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    dataset_id uuid NOT NULL REFERENCES eval_datasets (id) ON DELETE CASCADE,
    position   integer NOT NULL,
    variables  jsonb NOT NULL,
    expected   jsonb NOT NULL,
    UNIQUE (dataset_id, position)
);

-- One run tries every item with each prompt version on each model. The eval runner takes
-- queued runs with SKIP LOCKED, so Postgres itself is the job queue.
CREATE TABLE eval_runs (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    team_id         uuid NOT NULL REFERENCES teams (id) ON DELETE CASCADE,
    dataset_id      uuid NOT NULL REFERENCES eval_datasets (id) ON DELETE CASCADE,
    prompt_name     text NOT NULL,
    prompt_versions integer[] NOT NULL,
    models          text[] NOT NULL,
    status          text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'done', 'failed')),
    error           text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    started_at      timestamptz,
    finished_at     timestamptz
);
CREATE INDEX eval_runs_queued_idx ON eval_runs (created_at) WHERE status = 'queued';
CREATE INDEX eval_runs_team_idx ON eval_runs (team_id, created_at);

-- Raw outputs are kept, so scores can be recomputed later without paying for the calls again.
CREATE TABLE eval_results (
    run_id               uuid NOT NULL REFERENCES eval_runs (id) ON DELETE CASCADE,
    item_id              uuid NOT NULL REFERENCES eval_items (id) ON DELETE CASCADE,
    prompt_version       integer NOT NULL,
    model_id             text NOT NULL,
    output               text,
    score                real CHECK (score BETWEEN 0 AND 1),
    latency_ms           double precision,
    cost_micro_inr       bigint NOT NULL DEFAULT 0,
    judge_cost_micro_inr bigint NOT NULL DEFAULT 0,
    error                text,
    created_at           timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, item_id, prompt_version, model_id)
);

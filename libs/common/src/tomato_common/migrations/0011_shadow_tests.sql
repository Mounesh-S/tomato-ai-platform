-- One shadow test per team: a sample of its answered requests is also sent to another model, in the background.
CREATE TABLE shadow_tests (
    team_id        uuid PRIMARY KEY REFERENCES teams (id) ON DELETE CASCADE,
    model_id       text NOT NULL,
    sample_percent smallint NOT NULL CHECK (sample_percent BETWEEN 1 AND 100),
    started_at     timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER shadow_tests_changed AFTER INSERT OR UPDATE OR DELETE ON shadow_tests
    FOR EACH STATEMENT EXECUTE FUNCTION bump_config_version();

-- Numbers only: the shadow's answer text is never stored.
CREATE TABLE shadow_results (
    id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    team_id           uuid NOT NULL REFERENCES teams (id) ON DELETE CASCADE,
    request_id        text NOT NULL,
    model_id          text NOT NULL,
    succeeded         boolean NOT NULL,
    http_status       smallint,
    latency_ms        double precision NOT NULL,
    prompt_tokens     integer NOT NULL CHECK (prompt_tokens >= 0),
    completion_tokens integer NOT NULL CHECK (completion_tokens >= 0),
    cost_micro_inr    bigint NOT NULL CHECK (cost_micro_inr >= 0),
    agreement         real CHECK (agreement BETWEEN 0 AND 1),
    schema_ok         boolean,
    created_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX shadow_results_team_time_idx ON shadow_results (team_id, created_at);

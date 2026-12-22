-- One row per authenticated request, including rejected, failed and cancelled ones.
CREATE TABLE traces (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    request_id          text NOT NULL UNIQUE,
    started_at          timestamptz NOT NULL,
    team_id             uuid NOT NULL REFERENCES teams (id) ON DELETE CASCADE,
    api_key_id          uuid NOT NULL,
    session_id          text,
    route_name          text,
    strategy            text,
    requested_model     text,
    provider            text,
    model_id            text,
    stream              boolean NOT NULL,
    status              text NOT NULL CHECK (status IN ('ok', 'error', 'cancelled')),
    http_status         smallint NOT NULL,
    error_type          text,
    error_message       text,
    attempts            jsonb NOT NULL,
    used_fallback       boolean NOT NULL,
    prompt_tokens       integer NOT NULL CHECK (prompt_tokens >= 0),
    completion_tokens   integer NOT NULL CHECK (completion_tokens >= 0),
    usage_estimated     boolean NOT NULL,
    cost_micro_inr      bigint NOT NULL CHECK (cost_micro_inr >= 0),
    latency_ms          double precision NOT NULL,
    first_token_ms      double precision,
    gateway_overhead_ms double precision
);
CREATE INDEX traces_started_at_idx ON traces USING brin (started_at);
CREATE INDEX traces_team_time_idx ON traces (team_id, started_at);
CREATE INDEX traces_session_idx ON traces (session_id, started_at) WHERE session_id IS NOT NULL;

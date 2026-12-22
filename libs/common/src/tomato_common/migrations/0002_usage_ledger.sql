-- One row per answered request: the durable copy of spend that Redis budget counters are rebuilt from.
CREATE TABLE usage_ledger (
    id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    team_id           uuid NOT NULL REFERENCES teams (id) ON DELETE CASCADE,
    api_key_id        uuid NOT NULL,
    request_id        text NOT NULL,
    provider          text NOT NULL,
    model_id          text NOT NULL,
    prompt_tokens     integer NOT NULL CHECK (prompt_tokens >= 0),
    completion_tokens integer NOT NULL CHECK (completion_tokens >= 0),
    -- Millionths of a rupee, so tiny requests are not rounded to zero.
    cost_micro_inr    bigint NOT NULL CHECK (cost_micro_inr >= 0),
    usage_estimated   boolean NOT NULL,
    created_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX usage_ledger_team_time_idx ON usage_ledger (team_id, created_at);

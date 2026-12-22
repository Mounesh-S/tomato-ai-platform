CREATE EXTENSION IF NOT EXISTS vector;

-- Saved answers, never shared between teams. Exact repeats match on exact_hash; questions with the
-- same meaning match on the embedding, but only inside the same scope (route, model, settings, context).
CREATE TABLE cache_entries (
    id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    team_id            uuid NOT NULL REFERENCES teams (id) ON DELETE CASCADE,
    scope_hash         bytea NOT NULL,
    exact_hash         bytea NOT NULL,
    question_embedding vector(384),
    answer             jsonb NOT NULL,
    created_at         timestamptz NOT NULL DEFAULT now(),
    expires_at         timestamptz NOT NULL
);
CREATE INDEX cache_entries_exact_idx ON cache_entries (team_id, exact_hash);
CREATE INDEX cache_entries_scope_idx ON cache_entries (team_id, scope_hash);
CREATE INDEX cache_entries_expiry_idx ON cache_entries (expires_at);

ALTER TABLE traces ADD COLUMN cache_result text CHECK (cache_result IN ('exact_hit', 'semantic_hit', 'miss'));

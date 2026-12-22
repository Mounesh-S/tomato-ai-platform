CREATE TABLE teams (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name           text NOT NULL UNIQUE CHECK (length(name) BETWEEN 1 AND 100),
    -- NULL budget means no limit.
    token_budget   bigint CHECK (token_budget >= 0),
    budget_paise   bigint CHECK (budget_paise >= 0),
    blocked_topics text[] NOT NULL DEFAULT '{}',
    created_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE api_keys (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    team_id    uuid NOT NULL REFERENCES teams (id) ON DELETE CASCADE,
    -- Only the SHA-256 of the key is kept; the key itself is shown once.
    key_hash   bytea NOT NULL UNIQUE CHECK (octet_length(key_hash) = 32),
    prefix     text NOT NULL,
    -- NULL means the platform default applies.
    rpm        integer CHECK (rpm > 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    revoked_at timestamptz
);
CREATE INDEX api_keys_team_id_idx ON api_keys (team_id);

CREATE TABLE routes (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    team_id         uuid NOT NULL REFERENCES teams (id) ON DELETE CASCADE,
    name            text NOT NULL,
    strategy        text NOT NULL,
    -- Empty means every enabled model, so new models apply to existing teams.
    candidates      text[] NOT NULL DEFAULT '{}',
    timeout_ms      integer NOT NULL CHECK (timeout_ms > 0),
    max_retries     smallint NOT NULL CHECK (max_retries BETWEEN 0 AND 5),
    cache_enabled   boolean NOT NULL,
    cache_threshold real NOT NULL CHECK (cache_threshold BETWEEN 0 AND 1),
    cache_ttl_s     integer NOT NULL CHECK (cache_ttl_s > 0),
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (team_id, name)
);

-- Gateways poll this one number and reload their cached config when it changes.
CREATE TABLE config_version (
    id      boolean PRIMARY KEY DEFAULT true CHECK (id),
    version bigint NOT NULL
);
INSERT INTO config_version (version) VALUES (1);

CREATE FUNCTION bump_config_version() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE config_version SET version = version + 1;
    RETURN NULL;
END;
$$;

CREATE TRIGGER teams_changed AFTER INSERT OR UPDATE OR DELETE ON teams
    FOR EACH STATEMENT EXECUTE FUNCTION bump_config_version();
CREATE TRIGGER api_keys_changed AFTER INSERT OR UPDATE OR DELETE ON api_keys
    FOR EACH STATEMENT EXECUTE FUNCTION bump_config_version();
CREATE TRIGGER routes_changed AFTER INSERT OR UPDATE OR DELETE ON routes
    FOR EACH STATEMENT EXECUTE FUNCTION bump_config_version();

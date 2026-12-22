-- A team's named prompts. Versions are never edited: a change is a new version, and a label
-- (like "production") points at the version apps get. Moving a label is the promote step.
CREATE TABLE prompts (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    team_id    uuid NOT NULL REFERENCES teams (id) ON DELETE CASCADE,
    name       text NOT NULL CHECK (name ~ '^[a-z0-9][a-z0-9_-]{0,63}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (team_id, name)
);

CREATE TABLE prompt_versions (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    prompt_id  uuid NOT NULL REFERENCES prompts (id) ON DELETE CASCADE,
    version    integer NOT NULL CHECK (version > 0),
    messages   jsonb NOT NULL,
    model      text,
    params     jsonb NOT NULL DEFAULT '{}',
    note       text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (prompt_id, version)
);

CREATE TABLE prompt_labels (
    prompt_id  uuid NOT NULL REFERENCES prompts (id) ON DELETE CASCADE,
    label      text NOT NULL CHECK (label ~ '^[a-z][a-z0-9_-]{0,31}$'),
    version_id uuid NOT NULL REFERENCES prompt_versions (id) ON DELETE CASCADE,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (prompt_id, label)
);

-- Gateways drop their cached prompts when a label moves, so a promote is live within one poll.
CREATE TRIGGER prompt_labels_changed AFTER INSERT OR UPDATE OR DELETE ON prompt_labels
    FOR EACH STATEMENT EXECUTE FUNCTION bump_config_version();

ALTER TABLE traces
    ADD COLUMN prompt_name    text,
    ADD COLUMN prompt_version integer;

-- One A/B test per team: a sticky share of its users is served by another of its routes instead of the default.
CREATE TABLE route_experiments (
    team_id         uuid PRIMARY KEY REFERENCES teams (id) ON DELETE CASCADE,
    variant_route   text NOT NULL CHECK (variant_route <> 'default'),
    variant_percent smallint NOT NULL CHECK (variant_percent BETWEEN 1 AND 99),
    started_at      timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (team_id, variant_route) REFERENCES routes (team_id, name) ON DELETE CASCADE
);
CREATE TRIGGER route_experiments_changed AFTER INSERT OR UPDATE OR DELETE ON route_experiments
    FOR EACH STATEMENT EXECUTE FUNCTION bump_config_version();

ALTER TABLE traces ADD COLUMN experiment_arm text CHECK (experiment_arm IN ('control', 'variant'));
CREATE INDEX traces_experiment_idx ON traces (team_id, started_at) WHERE experiment_arm IS NOT NULL;

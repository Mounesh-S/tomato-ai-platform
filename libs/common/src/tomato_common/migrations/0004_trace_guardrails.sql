ALTER TABLE traces
    ADD COLUMN pii_redacted_count integer NOT NULL DEFAULT 0 CHECK (pii_redacted_count >= 0),
    ADD COLUMN json_repair_used   boolean NOT NULL DEFAULT false;

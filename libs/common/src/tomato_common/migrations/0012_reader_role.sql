-- A read-only role for services that only report (the MCP server): a few tables, never keys, prompts or routes.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tomato_reader') THEN
        CREATE ROLE tomato_reader NOLOGIN;
    END IF;
    IF coalesce(current_setting('tomato.app_db_user', true), '') = '' THEN
        RAISE EXCEPTION 'tomato.app_db_user is not set: run migrations with python -m tomato_common.migrate';
    END IF;
    -- The app login may switch to this role, and so give up everything else for that connection.
    EXECUTE format('GRANT tomato_reader TO %I', current_setting('tomato.app_db_user'));
END
$$;
GRANT USAGE ON SCHEMA public TO tomato_reader;
GRANT SELECT (id, name, budget_paise, token_budget, created_at) ON teams TO tomato_reader;
GRANT SELECT ON traces, usage_ledger, route_experiments, shadow_tests, shadow_results TO tomato_reader;

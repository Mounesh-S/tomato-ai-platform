# SQL shared by every service that reports on traffic, so the admin console and the MCP tools agree.

# Every attempt counts, so a model that keeps failing behind a fallback still shows up.
MODEL_ATTEMPTS = """
SELECT attempt->>'model_id' AS model_id, count(*) AS attempts,
       count(*) FILTER (WHERE attempt->>'outcome' = 'succeeded') AS succeeded,
       count(*) FILTER (WHERE attempt->>'outcome' = 'failed') AS failed,
       count(*) FILTER (WHERE attempt->>'outcome' = 'circuit_open') AS skipped,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY (attempt->>'duration_ms')::float)
           FILTER (WHERE attempt->>'outcome' = 'succeeded') AS p50_ms,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY (attempt->>'duration_ms')::float)
           FILTER (WHERE attempt->>'outcome' = 'succeeded') AS p95_ms
FROM traces, jsonb_array_elements(attempts) AS attempt
WHERE started_at >= now() - make_interval(mins => $1)
GROUP BY 1
"""

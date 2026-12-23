# Tomato AI Platform — Decisions

We decide one item at a time. No code until all are decided.

## Submission rules (from the hackathon form)
- Deadline: Sun 27 Dec 2026, 11:59 PM IST. Links lock once submitted.
- Public GitHub repo, created after 21 Dec 2026 12 AM, with commits across the 5 days.
- No secrets in the repo or its history.
- Live link required: works in incognito, runs without us, stays up until 31 Jan 2027.
- README.md: setup, .env.example, test logins, feature status, AI usage log.
- ARCHITECTURE.md: diagram, data model, trade-offs.
- Required endpoints and tool names kept exactly.
- "What you built" in 3 lines (max 600 chars); an AI interview starts from it.

| # | Decision | Status | Choice |
|---|----------|--------|--------|
| 1 | Gateway language | decided | Python (FastAPI, async) |
| 2 | Control plane language | decided | Python (FastAPI), separate service, shared code in a common folder |
| 3 | Admin UI | decided | React + Vite, static files, calls control plane API |
| 4 | Main database | decided | Postgres |
| 5 | Semantic cache store + embedding model | decided | pgvector in Postgres (team_id filter, TTL column); local small embedding model (bge-small via fastembed) |
| 6 | Queue for traces | decided | Redis Streams (same Redis as rate limits), consumer group worker |
| 7 | Trace store | changed while building | Postgres, one plain `traces` table with a time index, behind a TraceWriter interface so ClickHouse can come back later. Not partitioned yet: daily partitions need a scheduled job with schema rights, which the app role must not have; add it when volume needs it |
| 8 | Real LLM providers (2+) | decided | OpenAI, Anthropic, Gemini, Groq + a mock provider (OpenAI + Groq first, Anthropic + Gemini on day 3; Gemini gets a quirks layer). Extensible: one adapter interface; any OpenAI-compatible provider added by config only (name, base_url, key, models, prices) |
| 9 | Eval runner design | decided | Background worker (jobs via Redis). Scoring per dataset: exact match, JSON field match, or AI judge (1-5). Report: accuracy, p50/p95 latency, ₹ cost per prompt version × model |
| 10 | Refund agent design | decided | Plain async Python tool loop, OpenAI SDK pointed at gateway. Stateless (chat state in Redis), orders in Postgres, idempotent refund tool, human approval above ₹5,000, max 6 steps |
| 11 | Where it runs (public deploy for their tests) | decided (for now) | Run locally with Docker Compose on day 1, deploy the skeleton to Azure for Students (one B2s VM) on day 2, redeploy daily |
| 12 | Repo layout | decided | One repo: services/{gateway,control-plane,trace-worker,eval-runner}, apps/{refund-agent,admin-ui}, libs/common, one docker-compose.yml at root |
| 13 | Connection pooling (PgBouncer) | decided | Not now: few services, small asyncpg pools, gateway hot path avoids Postgres. Add PgBouncer when running many gateway replicas (needs asyncpg prepared-statement settings) |
| 14 | Security baseline | decided | Least privilege everywhere: Postgres/Redis on an internal network with no host ports, passwords on both, limited app DB role, non-root containers, Caddy exposes only the needed paths |
| 15 | Exact cache store | changed while building | Postgres (same `cache_entries` table, indexed hash), not Redis: Redis runs `noeviction` and holds rate limits and budgets, so filling it with answers could make those writes fail |
| 16 | Numbers in cached questions | decided | Numbers and IDs must match exactly before two questions share an answer: measured, "What is 2+2?" vs "What is 2+3?" scores 0.94, above the 0.92 threshold |
| 17 | Blocked topics by meaning | not now | Measured with bge-small: "crypto" vs "Should I buy bitcoin?" 0.65, unrelated questions ~0.45. Too close to block safely, so topics stay keyword-only |
| 18 | Eval job queue | changed while building | Postgres (`eval_runs` with `FOR UPDATE SKIP LOCKED`), not a Redis queue: runs and results already live in Postgres, so one store means no lost or doubled jobs, and a restarted runner resumes a run without paying for finished calls |
| 19 | How the eval runner calls the gateway | decided | Over the internal network like any app, with a key it creates for the run and revokes at the end (never stored in plain text), the cache bypassed, and an answer from a fallback model counted as a failure so it is never credited to the wrong model |
| 20 | Mock shop tables | changed while building | `shop_*` tables in schema public, not a `shop` schema: the app role's grants cover public only, so a new schema would need new grants. Ages are stored as "days ago" so the demo cases still behave the same in January |
| 21 | Refund rules | decided | Money rules live in code (`RefundPolicy`), not the prompt: `issue_refund` re-checks them, one refund per order is a unique key, and the reply's "refunded" / "escalated" is only shown when a tool really did it |
| 22 | JSON answer with tools on Groq | changed while building | Groq refuses `response_format` together with tools, so the gateway leaves it out there (per-provider config) and still checks the final answer itself, with one repair try |
| 23 | Bad tool call from a model | changed while building | Groq answers 400 when gpt-oss calls a tool that doesn't exist; per-provider error codes now mark that as a model failure, so the next model gets a turn. Gemini needs a signature on earlier tool calls, so calls made by another model get Google's documented stand-in |
| 24 | Showing the agent's work | decided | The chat page streams one JSON line per event (tool started, tool finished, reply) and shows each step live in plain words, folded once done, instead of a spinner. One open ticket per order is a unique key, so a model that hands an order over twice gets the same ticket |
| 25 | Agent speed | measured | The gateway adds 4–9 ms per call; the time is the model. Thinking off (`reasoning_effort: none`, translated to `low` for Groq's gpt-oss) took Gemini Flash Lite from 2.3 s to 1.0 s per call (median of 5), and the rule check now carries the order details, so one round trip less. The 5 demo cases went from 88 s to 31 s in total on free-tier keys; Groq answers in ~0.45 s when its daily quota allows |
| 26 | More models, quicker fallback | measured | Free quotas are per model, so the catalog adds Groq `qwen3.8-27b` (0.38 s per call) and `gemini-3.1-flash-lite`. Outside a team's list the fallback now tries the fastest model first (ties: cheapest), so a slow "best quality" model is the last resort, not the first. Each model alone on the 5 agent cases: qwen 5/5 (1.8 s), gpt-oss-120b 5/5 (2.5 s), gemini-3.5-flash-lite 5/5 (2.3 s), gemini-3.1-flash-lite 0/5 then 5/5 (it loops to the step limit), so the agent uses the first three. "Thinking off" is translated per model: gpt-oss takes `low`, Qwen and Gemini take `none` |
| 27 | Admin sign-in | decided | One password from `.env` (`ADMIN_PASSWORD`; console off while empty). Sessions are stateless signed cookies (`expiry.signature`, key derived from the password, so changing it logs everyone out), HttpOnly + Secure + SameSite=Strict on `/api`, plus a required `X-Tomato-Admin: 1` header that browsers never send cross-site, and 10 login tries per 10 min per address |
| 28 | Admin reuses team endpoints | decided | Prompts and evals already have team endpoints; a signed-in admin calls the same ones with `X-Tomato-Team: <id>` instead of a team key, so there is one code path, not an admin copy. A team key can never use that header |
| 29 | Dashboard numbers | decided | "Errors" are 5xx (our side or providers'); 4xx (limits, guardrails) are counted apart as "rejected". Latency percentiles count successful answers only. Model health counts every attempt, so a model failing behind a fallback still shows. Charts list every time bucket, empty ones as zero |
| 30 | Admin UI stack | changed while building | Plain ES modules served by Caddy from `apps/admin-ui` (read-only mount), not React + Vite: no Node build in the images and nothing to compile on the VM. Strict CSP (`script-src 'self'`, no inline code, no other origins); every server value is set as text, never markup. One module per page, one registry line per page |
| 31 | Cache under load | measured | The first load test gave overhead p95 133 ms with the cache on, 6 ms without: 50 questions queued for one CPU-bound embedding model. Now one model thread, at most 2 questions waiting; beyond that the meaning match is skipped (exact match still checked), and the gateway's Postgres pool went from 10 to 25. Result: p95 26 ms with a realistic 1 s mock, 50 ms at 7× the request rate. A burst loses some meaning-match hits instead of adding latency |
| 32 | Schema error text | decided | A failed JSON-schema check reports the path, the rule and what the schema expects, never the answer's value: jsonschema's own message quotes the value (e.g. a phone number), which would reach the client, the trace and the repair prompt. Built from the schema, it cannot leak, even PII the regexes would miss |
| 33 | Hindi PII | decided | Same one-pass regex, no NER model: Devanagari digits in phones and Aadhaar (Python's `\d` already matches them; first-digit ranges and +९१ added), and names and addresses announced by Hindi labels ("मेरा नाम …", "पता: …"). A label counts only after an owner word or before a form colon, so "इनाम" or "मुझे पता नहीं" stay. Only the value is replaced; the label stays so the model keeps the meaning. Costs ~0.75 ms more on a 5,500-character message. A name with no label is not caught: that needs a model and was left out |

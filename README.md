# Tomato AI Platform

The LLM gateway that Tomato's product teams ship on: one OpenAI-compatible API with routing,
fallbacks, caching, guardrails, budgets, a prompt registry, evals and tracing — proven by a
refund-resolution agent that talks to LLMs only through the gateway.

- Plan: [docs/PLAN.md](docs/PLAN.md)
- Decisions: [docs/DECISIONS.md](docs/DECISIONS.md)
- Task list: [docs/TASKS.md](docs/TASKS.md)

## Live

| What | Where | Login |
|---|---|---|
| Gateway (OpenAI-compatible) | `https://tomato-ai-gateway.duckdns.org/v1/chat/completions` | Key from `POST /api/eval/team` (below) |
| Admin console | https://tomato-ai-gateway.duckdns.org/admin/ | Test login for judging, password `judge-Xgotg6aABpb_8b63` | <!-- gitleaks:allow -->
| Refund agent | https://tomato-ai-gateway.duckdns.org/agent | None (60 messages per hour per visitor) |
| MCP tools | `https://tomato-ai-gateway.duckdns.org/mcp` | Bearer token `2ZMJbNqQERJTG4k48tsKux27hMKNDX3YfpFJDWDkK88` (read-only tools) | <!-- gitleaks:allow -->

Try it in 60 seconds:

```bash
URL=https://tomato-ai-gateway.duckdns.org
KEY=$(curl -s -X POST $URL/api/eval/team -H 'content-type: application/json' \
  -d '{"rpm": 30, "budget_inr": 5, "blocked_topics": ["crypto"]}' | jq -r .api_key)
curl -s $URL/v1/chat/completions -H "Authorization: Bearer $KEY" -H 'content-type: application/json' \
  -d '{"model": "auto", "messages": [{"role": "user", "content": "Say hello in Hindi"}]}'
# Fallback: make Groq fail and watch another provider answer (X-Tomato-Provider, X-Tomato-Fallback headers)
curl -si $URL/v1/chat/completions -H "Authorization: Bearer $KEY" -H 'X-Tomato-Chaos: fail-provider=groq' \
  -H 'content-type: application/json' -d '{"model": "auto", "messages": [{"role": "user", "content": "hi"}]}'
```

Every reply carries `X-Tomato-Request-Id`, `-Provider`, `-Model`, `-Route`, `-Fallback`, `-Attempts`, `-Cache` and
`-Cost-Micro-Inr`; `/admin/#/traces?trace=<request id>` opens that request's trace in the admin console.

## Feature status

| Item | Status | Where to see it |
|---|---|---|
| M1 Per-team keys | Done | `POST /api/eval/team`; admin → Teams & keys (create, revoke, per-key RPM) |
| M2 Routing, fallback, retries, breaker, chaos | Done | Routes page (cheapest / fastest / best quality, "Try order now"); `X-Tomato-Chaos`; model health table |
| M3 ₹ and token budgets, RPM, 429s | Done | Team limits; 429 `budget_exceeded` / `rate_limit_exceeded` with `Retry-After`; platform daily ₹ cap |
| M4 Semantic cache with hit rate | Done | Exact + meaning match per route; dashboard cache hit rate; `X-Tomato-Cache` |
| M5 PII, blocked topics, JSON schema with repair | Done | PII masked and restored (incl. Hindi); 400 on blocked topics; one repair try, then 422 |
| M6 Versioned prompts, evals, promote without deploy | Done | Prompts & evals page: versions, diff, eval runs with a "best" pick, one-click promote |
| M7 Traces + dashboard (p50/p95, errors, spend by team) | Done | Dashboard and Traces pages; every attempt in each trace |
| M8 Refund agent | Done | `/agent`: tools on a mock shop, refunds once, escalates over ₹5,000, live steps |
| G1 Admin UI | Done | `/admin/` |
| G2 Load test: 50 streams, overhead p95 < 50 ms | Done | [Load test](#load-test): 25.9 ms p95 |
| G3 Shadow traffic | Done | Routes page → Shadow test |
| Bonus: Hindi PII | Done | Hindi digits, "मेरा नाम …", "पता: …" |
| Bonus: A/B routing | Done | Routes page → A/B test, with side-by-side numbers and "make B the default" |
| Bonus: MCP server | Done | `/mcp`, 7 read-only tools ([below](#mcp-tools)) |

Known limits are listed in [ARCHITECTURE.md](ARCHITECTURE.md#known-limits).

## Setup

```bash
cp .env.example .env              # fill in provider keys and long random passwords
uv tool install pre-commit        # one time
pre-commit install                # scans every commit for secrets
docker compose up -d --build      # everything, on http://localhost:8080
```

Set `TOMATO_ENABLE_MOCK=1` with no provider keys to run fully offline on the mock providers.

## MCP tools

Read-only questions about the platform from any MCP client, for example Claude Code:

```bash
MCP_TOKEN=2ZMJbNqQERJTG4k48tsKux27hMKNDX3YfpFJDWDkK88  # gitleaks:allow
claude mcp add --transport http tomato https://tomato-ai-gateway.duckdns.org/mcp --header "Authorization: Bearer $MCP_TOKEN"
# then ask: "Which team spent the most in the last day?"
```

Tools: `list_teams`, `top_spending_teams`, `team_overview`, `model_health`, `recent_errors`, `cache_stats`,
`experiments`. The server uses a database role that can read only these numbers (no keys, no prompts) and
cannot write.

## Deploy

One Azure VM (Ubuntu, Docker) in Korea Central: Gemini rejects requests from some regions (e.g. Hong Kong).
Only ports 80/443 are public (SSH only from the owner's IP); Caddy gets the HTTPS certificate itself.

```bash
# on the VM, with a production .env (new passwords, provider keys, SITE_ADDRESS=<domain>,
# TOMATO_ENABLE_MOCK=0, PLATFORM_DAILY_BUDGET_INR set)
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```

## Tests

```bash
uv run pytest tests/unit          # fast, no services needed
uv run pytest tests/contract      # the judges' contract, against the running stack
```

## Load test

50 concurrent streaming requests against a stack that only has the mock provider (no real keys, no cost):

```bash
TOMATO_ENABLE_MOCK=1 TOMATO_HTTP_PORT=8090 MOCK_LATENCY_MS=1000 GROQ_API_KEY= GEMINI_API_KEY= \
  docker compose -p tomato-load up -d --build
ADMIN_PASSWORD=<that stack's admin password> uv run python loadtest/stream_load.py --base-url http://localhost:8090
```

The script warms up with 100 requests on one team, then sends 500 on a fresh team (50 at a time, every question different, so the cache has to embed and search but never answers). Gateway overhead is the time before the answer starts that was not spent waiting on a provider, read back from that team's traces.

Results on a 12-core laptop, 23 Dec 2026 (target: overhead p95 under 50 ms):

| Mock answer time | Cache | Throughput | Overhead p50 / p95 |
|---|---|---|---|
| 1 s (like a real model) | on | 39 streams/s | 7.2 / 25.9 ms |
| 1 s | bypassed | 39 streams/s | 0.9 / 3.1 ms |
| 50 ms (worst case: 7× more requests a second) | on | 293 streams/s | 18.6 / 50.4 ms |

Almost all of the overhead is the cache's embedding model (~6 ms of CPU per question). When more than two questions are already waiting for it, the gateway skips only the meaning match for that request (exact repeats are still served), so a burst never queues behind the model.

## AI usage log

| Date | Tool | Used for |
|------|------|----------|
| 2026-12-21 | Claude Code | Planning and architecture decisions |
| 2026-12-21 | Codex, Gemini CLI, Claude Sonnet | Independent reviews of the plan ([docs/REVIEW.md](docs/REVIEW.md)) |
| 2026-12-22 | Claude Code | Built tasks 3–15 step by step (gateway, keys, streaming, routing, fallback, breaker, tests); I reviewed each task before committing |
| 2026-12-22 | External AI reviewer | Audits after each task; findings checked and fixed |
| 2026-12-22 | Claude Code | Built task 16 (Azure deploy), 17 (budgets, rate limits), 18 (trace pipeline), 19 (guardrails), 20 (cache), 21 (prompt registry) and 22 (eval runner); I reviewed each before committing |
| 2026-12-23 | Claude Code | Built task 23 (refund agent on a mock shop, plus the Groq/Gemini tool-call fixes it found); I reviewed it before committing |
| 2026-12-23 | Claude Code | Redesigned the agent chat page from UX research, measured and cut agent latency (88 s → 6 s for the demo), added faster fallback models (23b) and the admin API (24) |
| 2026-12-23 | Claude Code | Admin console (25), load test and the cache's burst guard (26), Hindi PII, A/B routing, shadow traffic and the MCP server (27), platform daily cap and docs (28); I reviewed each before committing |
| 2026-12-23 | External AI reviewer | Audit of tasks 23–26; its one code finding (schema errors quoting values) was checked and fixed a safer way |

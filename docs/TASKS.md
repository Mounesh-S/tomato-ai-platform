# Build tasks

One task at a time. For each task:

1. **Explain** — what we build and why, in simple words.
2. **Build** — small change, a few files.
3. **Review** — you read the code, ask questions, request changes.
4. **Commit** — only after you understand it, with a plain message.
5. **Push** — only when you say so.

| # | Task | What you learn | Commit message | Status |
|---|------|----------------|----------------|--------|
| 1 | Project basics: .gitignore, .env.example, README, secret check | how secrets stay out of git | Add project basics and secret scanning | done |
| 2 | Docker stack: Postgres, Redis, Caddy | what each service does, one URL for everything | Set up docker compose with postgres, redis and caddy | done |
| 3 | Gateway and control plane "hello" services + one Dockerfile | FastAPI app, health checks, Docker image layers | Add gateway and control plane services with health checks | done |
| 4 | Database tables: teams, API keys, routes | schema design, migrations | Add database migrations for teams, keys and routes | done |
| 5 | API keys + test hook `POST /api/eval/team` | hashing keys, creating a team | Add team creation and API keys | done |
| 6 | Provider list (`providers.yaml`) + `GET /api/eval/providers` | config-driven providers and prices | Add provider catalog | done |
| 7 | `/v1/chat/completions` with a fake provider | OpenAI request/response shape | Add chat completions endpoint with a mock provider | done |
| 8 | Key check with in-memory cache | auth on the hot path | Check API keys with an in-memory cache | done |
| 9 | Streaming (SSE) | how token streaming works | Support streaming responses | done |
| 10 | Real providers (OpenAI, Groq) | talking to provider APIs | Add OpenAI-compatible provider adapter | done |
| 11 | Routing: cheapest / fastest / best quality | ranking models | Route requests by team policy | done |
| 12 | Fallback with retries and backoff | handling 429, 5xx, timeouts | Fall back to other providers on errors | done |
| 13 | Circuit breaker | stop calling a dead provider | Add circuit breaker shared through redis | done |
| 14 | Chaos header | how the judges' tests fake an outage | Support the X-Tomato-Chaos header | done |
| 15 | Tests + GitHub check | proving it works | Add tests and CI | done |

| 16 | Live on Azure: VM, Caddy HTTPS, incognito check | deploying safely | Deploy to Azure | done |
| 17 | Budgets (tokens + ₹) and RPM per key, clear 429s, usage ledger (M3) | atomic limits in Redis | Add budgets and rate limits | done |
| 18 | Traces: queue → Redis Streams → trace worker → Postgres (M7) | async pipelines | Add async trace pipeline | done |
| 19 | Guardrails: PII redaction + restore, blocked topics, JSON schema repair (M5) | safe LLM input/output | Add guardrails | done |
| 20 | Cache: exact + semantic (Postgres, pgvector), hit rate (M4) | embeddings, similarity | Add exact and semantic cache | done |
| 21 | Prompt registry: versions, labels, promote without deploy (M6) | config without deploys | Add prompt registry | done |
| 22 | Eval runner: datasets, v1 vs v2 × 2 models, report (M6) | measuring LLM quality | Add eval runner | done |
| 23 | Refund agent with tools on a mock orders DB (M8) | agents and tools | Add refund agent | done |
| 23b | More fast models so answers keep coming when a free quota runs out | free-tier quotas | Add faster fallback models | done |
| 24 | Admin APIs + dashboard numbers: p50/p95, errors, spend (M7, G1) | reporting queries | Add admin and dashboard APIs | done |
| 25 | Admin UI: 5 pages (G1) | plain ES modules, no build step | Add admin UI | done |
| 26 | Load test: 50 streams, overhead p95 < 50 ms (G2) | measuring speed | Add load test and results | done |
| 27 | Bonus if time: Hindi PII, A/B routing, MCP server | extras | per bonus | done: Hindi PII, A/B, shadow, MCP |
| 28 | README, ARCHITECTURE.md, AI usage log, submit | explaining the system | Write final docs | docs and daily cap done; deploy, live checks, submit todo |

Target days: 11–16 Tue 22, 17–19 Wed 23, 20–22 Thu 24, 23–25 Fri 25, 26–27 Sat 26, 28 Sun 27.

The earlier version of all this code is kept in the git branch `backup/latest-snapshot`.

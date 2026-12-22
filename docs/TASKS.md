# Build tasks

One task at a time. For each task:

1. **Explain** — what we build and why, in simple words.
2. **Build** — small change, a few files.
3. **Review** — you read the code, ask questions, request changes.
4. **Commit** — only after you understand it, with a plain message.
5. **Push** — only when you say so.

| # | Task | What you learn | Commit message | Status |
|---|------|----------------|----------------|--------|
| 1 | Project basics: .gitignore, .env.example, README, secret check | how secrets stay out of git | Add project basics and secret scanning | todo |
| 2 | Docker stack: Postgres, Redis, Caddy | what each service does, one URL for everything | Set up docker compose with postgres, redis and caddy | todo |
| 3 | Gateway and control plane "hello" services + one Dockerfile | FastAPI app, health checks, Docker image layers | Add gateway and control plane services with health checks | todo |
| 4 | Database tables: teams, API keys, routes | schema design, migrations | Add database migrations for teams, keys and routes | todo |
| 5 | API keys + test hook `POST /api/eval/team` | hashing keys, creating a team | Add team creation and API keys | todo |
| 6 | Provider list (`providers.yaml`) + `GET /api/eval/providers` | config-driven providers and prices | Add provider catalog | todo |
| 7 | `/v1/chat/completions` with a fake provider | OpenAI request/response shape | Add chat completions endpoint with a mock provider | todo |
| 8 | Key check with in-memory cache | auth on the hot path | Check API keys with an in-memory cache | todo |
| 9 | Streaming (SSE) | how token streaming works | Support streaming responses | todo |
| 10 | Real providers (OpenAI, Groq) | talking to provider APIs | Add OpenAI-compatible provider adapter | todo |
| 11 | Routing: cheapest / fastest / best quality | ranking models | Route requests by team policy | todo |
| 12 | Fallback with retries and backoff | handling 429, 5xx, timeouts | Fall back to other providers on errors | todo |
| 13 | Circuit breaker | stop calling a dead provider | Add circuit breaker shared through redis | todo |
| 14 | Chaos header | how the judges' tests fake an outage | Support the X-Tomato-Chaos header | todo |
| 15 | Tests + GitHub check | proving it works | Add tests and CI | todo |

Next after these: budgets and rate limits, guardrails, traces, cache, prompt registry, evals, refund agent, admin UI (see PLAN.md).

The earlier version of all this code is kept in the git branch `backup/latest-snapshot`.

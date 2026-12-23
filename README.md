# Tomato AI Platform

The LLM gateway that Tomato's product teams ship on: one OpenAI-compatible API with routing,
fallbacks, caching, guardrails, budgets, a prompt registry, evals and tracing — proven by a
refund-resolution agent that talks to LLMs only through the gateway.

- Plan: [docs/PLAN.md](docs/PLAN.md)
- Decisions: [docs/DECISIONS.md](docs/DECISIONS.md)
- Task list: [docs/TASKS.md](docs/TASKS.md)

## Setup

```bash
cp .env.example .env              # then fill in the provider keys you have
uv tool install pre-commit        # one time
pre-commit install                # scans every commit for secrets
```

## Run

```bash
docker compose up -d --build
curl localhost:8080/healthz       # gateway
curl localhost:8080/api/health    # control plane
```

## Live

https://tomato-ai-120d18.koreacentral.cloudapp.azure.com — e.g. `curl -X POST <url>/api/eval/team`, then call `<url>/v1/chat/completions` with the returned key.

## Deploy

One Azure VM (Ubuntu, Docker) in Korea Central: Gemini rejects requests from some regions (e.g. Hong Kong).
Only ports 80/443 are public (SSH only from the owner's IP); Caddy gets the HTTPS certificate itself.

```bash
# on the VM, with a production .env (new passwords, provider keys, SITE_ADDRESS=<domain>, TOMATO_ENABLE_MOCK=0)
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

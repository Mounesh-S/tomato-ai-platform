# Tomato AI Platform — Full Plan (v2, after review)

Stack choices are in [DECISIONS.md](DECISIONS.md). Review that changed this plan: [REVIEW.md](REVIEW.md).
This file says **how every part works** and **what we build each day**.

---

## 1. The big picture

```
                    one URL (Caddy reverse proxy, HTTPS)
                                 │
        ┌────────────────────────┼─────────────────────────┐
        │ /v1/*                  │ /api/*                  │ /
        ▼                        ▼                         ▼
   ┌─────────┐            ┌──────────────┐           ┌───────────┐
   │ GATEWAY │◄─ config ──│ CONTROL PLANE│◄──────────│ ADMIN UI  │
   │ (hot    │  pub/sub + │ teams, keys, │           │ React     │
   │  path)  │  version   │ budgets,     │           └───────────┘
   └────┬────┘  poll      │ policies,    │
        │                 │ prompts,     │
        │                 │ evals, dash  │
        │                 └──────┬───────┘
        │                        │
   ┌────┴──────────────┐   ┌─────┴───────────────────────┐
   │ OpenAI  Anthropic │   │ POSTGRES + pgvector         │
   │ Gemini  Groq  Mock│   │ control data, cache, traces │
   └───────────────────┘   └─────────────▲───────────────┘
        │                                │ batch insert
        │ in-memory queue → batch XADD   │
        ▼                                │
   ┌─────────┐   Redis Stream "traces"  ┌┴─────────────┐
   │  REDIS  │─────────────────────────►│ TRACE WORKER │
   │ limits, │                          └──────────────┘
   │ budgets,│   Redis queue "evals"    ┌──────────────┐
   │ breaker,│─────────────────────────►│ EVAL RUNNER  │──► calls GATEWAY
   │ queues  │                          └──────────────┘
   └─────────┘                          ┌──────────────┐
                                        │ REFUND AGENT │──► calls GATEWAY only
                                        └──────────────┘
```

Caddy sends `/v1/*` to the gateway, `/api/*` to the control plane and everything else to the admin UI, so the live link is **one URL**.
Traces sit in Postgres behind a small `TraceWriter` interface, so ClickHouse can replace it later without touching the gateway.

---

## 2. Repo layout

```
tomato-ai-platform/
  docker-compose.yml        # everything starts with: docker compose up
  .env.example              # keys go in .env (never committed)
  .pre-commit-config.yaml   # gitleaks: blocks secrets before every commit
  Caddyfile
  config/providers.yaml     # providers, models, prices, quirks (add a provider = add lines here)
  libs/common/              # shared: db models, settings, PII, pricing, trace schema
  services/gateway/
  services/control-plane/
  services/trace-worker/
  services/eval-runner/
  apps/refund-agent/
  apps/admin-ui/
  loadtest/                 # k6 scripts + results
  tests/                    # unit + integration + "their hooks" contract tests
  README.md  ARCHITECTURE.md  docs/
```

Bonus folders (e.g. `apps/mcp-server/`) are added only if we build them.

---

## 3. One request, step by step (the hot path)

Target: gateway's own work **under 50 ms p95** (provider time not counted). Times below are targets; we **measure them on the real VM**.

| # | Step | How |
|---|------|-----|
| 1 | **Auth** | `Bearer tmt_...` → SHA-256 → in-memory cache (reloaded by pub/sub + version poll every 1–2 s) |
| 2 | **Rate limit + budget** | One Redis Lua call: sliding-window RPM per key + reserve worst-case cost for the team |
| 3 | **Prompt registry** | If request names a prompt (`X-Tomato-Prompt: refund-agent@production`), fill variables (cached) |
| 4 | **Guardrails in** | PII redaction + blocked topics, run in a **thread executor** (never blocks other requests) |
| 5 | **Cache** | Exact-match first (hash of full request, ~0 ms) → then semantic (embedding in executor → pgvector) |
| 6 | **Route** | Pick providers by policy; drop ones with an open breaker or chaos header |
| 7 | **Call provider** | Adapter, one overall deadline + first-byte timeout; on 429 / 5xx / timeout → backoff → next provider |
| 8 | **Guardrails out** | JSON-schema check + one repair retry; put real PII values back (stream-safe) |
| 9 | **Accounting** | Provider's real token counts → ₹ → settle the reservation |
| 10 | **Trace** | Put on an in-memory queue; a background task sends batches to Redis. Never waits, never fails the request |

Speed tricks: uvicorn + uvloop, several workers, `orjson`, one shared `httpx` client per provider with explicit pool limits, embedding model loaded at startup, no database call per request except the semantic cache.

---

## 4. Each feature in detail

### M1 — Gateway (OpenAI-compatible)
- `POST /v1/chat/completions`: same shape as OpenAI, `stream: true` (SSE) and `tools` / `tool_calls`. `GET /v1/models` lists models plus `auto`.
- **Provider adapters**, one interface: `complete(req)` and `stream(req)`, both return the OpenAI format.
  - `openai_compatible`: OpenAI, Groq (and any similar provider = config lines only). Reads usage from `usage` **or** `x_groq.usage`.
  - `gemini`: the OpenAI-compatible adapter **plus a quirks layer** — fills missing tool-call `index`/`id`, echoes `thought_signature`, no reliance on `json_schema`.
  - `anthropic`: real translation (system prompt, tools, stream events).
  - `mock`: fixed latency and failure rate, for the load test and offline dev only.
- Always send `stream_options.include_usage: true`. Hidden SDK retries are turned off; the gateway owns retries.
- Model IDs and prices live only in `providers.yaml`, checked against the providers' pricing pages on the day we write it.
- Response headers: `X-Tomato-Request-Id`, `X-Tomato-Provider`, `X-Tomato-Cache`, `X-Tomato-Fallback`.

### M2 — Routing and resilience
- **Model name**: a known model goes to that model. Unknown or `auto` → team policy.
- **Per-route policy** (`X-Tomato-Route`, default `default`): strategy, candidates, timeout, retries, cache on/off, cache threshold/TTL.
- **Strategies**: `cheapest` (price table), `fastest` (moving average latency), `best_quality` (score in config).
- **Fallback**: on 429, 5xx, timeout, connection error → retry once with backoff + jitter (respects `Retry-After`) → next provider. If the team's list runs out, fall through to **any other healthy real provider**.
- **Streaming rule**: switch provider only **before the first byte** reaches the client. After that: an error event + `[DONE]`, recorded in the trace.
- **Circuit breaker** per provider+model, **state shared in Redis** across workers: opens after ≥50% errors with at least 5 requests in the window, open 30 s, half-open lets 1 probe through.
- **Chaos header** `X-Tomato-Chaos: fail-provider=<name>` (comma list ok): that provider fails at once with a fake 503 for this request only. **Never counted in the breaker.**

### M3 — Budgets and rate limits
- Per team: monthly **token** and **₹** budgets (UTC month). Per key: **RPM**.
- Money is stored as **integer paise**. ₹ = tokens × model price (input/output separately) × fixed USD→INR rate from config.
- **Reserve worst case** (`max_tokens` × the dearest planned model's price), in the same Lua call as the rate limit. Each reservation has an ID and a TTL, so a crash or disconnect releases it.
- A request may **start while spent + in-flight reservations < budget** (so a small budget still allows its first request); overshoot is at most one request's real cost.
- **Settle** with the provider's real `usage`. If a stream ends without usage → estimate with a tokenizer, mark it `estimated` in the trace. Never record 0.
- Clear 429, OpenAI-style: `{"error":{"type":"rate_limit_exceeded"|"budget_exceeded","message":"Team 'support' used ₹500.00 of ₹500.00 this month"}}` + `Retry-After` + `X-RateLimit-*`.

### M4 — Semantic cache
- **Exact cache first** (Postgres, hash of the full request; not Redis, see decision 15) → **semantic cache second** (pgvector). Numbers and IDs in the question must match exactly (decision 16).
- Table `cache_entries`: team_id, scope (route + model/policy + prompt version + params + schema hash), embedding vector(384), response, expires_at. Plain index on `(team_id, scope)` + exact vector scan per team (fast with few teams; HNSW only if needed).
- Hit if similarity ≥ **threshold** (per route, default 0.92). **TTL** per route (default 1 h). Teams never share entries.
- Not cached: requests with tools, temperature above 0.7, `n` > 1, the chaos header, `X-Tomato-Cache: bypass`, or **any PII found**. Budget and RPM checks run before the cache.
- Stream + cache hit → replay the cached answer as a stream. A whole answer is saved before the reply goes out, so an instant repeat hits; a streamed answer is saved just after the stream ends.
- Known limit: a small embedding model can score a sentence and its negation ("refund it" / "do not refund it") as close; the 0.92 threshold and the number guard reduce but don't remove this.
- **Hit-rate metric**: trace field `cache_result` + `GET /api/metrics/cache` (team key, own team only) + dashboard tile. Response header `X-Tomato-Cache: exact_hit | semantic_hit | miss`.

### M5 — Guardrails
- **PII redaction** on every outgoing path: user/system messages, tool arguments, tool results, error messages, eval data, logs.
  - phone: Indian mobile, optional `+91` / `91` / `0`, 10 digits starting 6–9, spaces/dashes ok
  - email
  - Aadhaar: any 12-digit number starting 2–9 (4-4-4 or joined). Verhoeff checksum only raises confidence; it is not required.
  - PAN: `[A-Z]{3}[ABCFGHLJPT][A-Z][0-9]{4}[A-Z]`
  - One compiled pattern, run in an executor.
  - The model sees `[PHONE_1]`. The mapping lives only in memory for that request, so real values go back into the answer and tool-call arguments. **Stream-safe restore**: hold back text that could be the start of a placeholder until the next chunk.
- **Blocked topics** per team: keyword match first (whole words at word starts, user messages only), embedding check only if needed (comes with the embedding model in the cache task). Blocked → 400 `{"error":{"type":"blocked_topic",...}}`.
- **JSON schema**: if `response_format: {type: "json_schema"}` → validate on our side (all providers). Invalid → **one repair call** → still invalid → 422 with the errors. Streams with a schema are buffered.

### M6 — Prompt registry and evals
- Tables: `prompts`, `prompt_versions` (template with `{{variables}}`, model, params), `prompt_labels` (`production`, `staging`).
- **Promote without deploy**: move the label → a trigger bumps `config_version` → every gateway's 2 s poll drops its cached prompts. Apps call `X-Tomato-Prompt: name`, `name@label` or `name@3` with `prompt_variables` in the body. Prompts are per team, managed with the team key: `POST /api/prompts/{name}/versions`, `GET /api/prompts[/{name}]`, `PUT /api/prompts/{name}/labels/{label}`.
- Each trace records prompt name + version.
- **Eval datasets**: items with inputs + expected output. Scorers: `exact`, `json_fields` first; `llm_judge` (1–5, temperature 0, judge model ≠ tested model) last.
- **Eval run**: prompt versions × models. Runner calls the gateway (cache bypass), bounded concurrency, per-item timeout, stores raw outputs so scores can be recomputed. Jobs queue in Postgres (decision 18); API with the team key: `POST /api/evals/datasets`, `POST /api/evals/runs`, `GET /api/evals/runs/{id}`.
- **Report**: accuracy, p50/p95 latency, total ₹, failures — with a "Promote" button.

### M7 — Observability
- Postgres table `traces` (one table, time index), one row per authenticated request **including rejected, blocked, failed and cancelled ones** (requests with no valid key are not traced, so bots can't fill the table): time, request_id, team, key, route, strategy, requested model, final provider + model, attempts (JSON list), fallback, cache_hit, status, error type, tokens, usage_estimated, ₹, latency, gateway overhead, time to first token, prompt version, PII count, stream, agent session id.
- Dashboard (Postgres `percentile_cont`): p50/p95 latency, error rate, spend by team, cache hit rate, fallback rate, provider health.
- Trace list with filters (team, session, status) and a detail view of every attempt.

### M8 — Refund agent
- Mock orders database (`shop_` tables in schema public): customers, orders, order_items, refunds. ~50 seeded orders covering real cases (damaged, late, already refunded, out of window, high value).
- Tools: `lookup_order`, `list_customer_orders`, `check_refund_eligibility`, `issue_refund`, `escalate_to_human` (rename if the brief gives exact names).
- Plain async loop, OpenAI SDK → **our gateway** with its own team key. Max 6 steps. Chat state in Redis.
- **Rules enforced in tool code**, not just the prompt: idempotency key on `issue_refund`, > ₹5,000 → escalate.
- System prompt from the registry (`refund-agent@production`), final decision checked by JSON schema.
- `X-Tomato-Session` on every call → the trace list shows the whole conversation as one timeline.
- Small chat page + a scripted 5-case demo. PII demo: phone typed by customer → model sees `[PHONE_1]` → tool gets the real number.

### Test hooks (exact contract, on only when `TOMATO_EVAL_HOOKS=1`)
- `POST /api/eval/team` with optional `{"rpm", "budget_inr", "blocked_topics"}` → team + one key + default policy, usable immediately → response exactly `{"api_key": "..."}`.
- `GET /api/eval/providers` → exactly `{"providers": ["openai","anthropic","gemini","groq"]}` (the names the chaos header accepts).
- `"model": "auto"` and unknown models route by the team's policy.
- `tests/test_contract.py` repeats exactly what their tests do, run before every deploy.

---

## 5. Good to have + bonus

| Item | Plan | When |
|------|------|------|
| **G1 Admin UI** | 5 pages: Dashboard, Teams & Keys, Routes/Policies, Prompts & Evals (promote), Traces. Admin password from `.env`. | Day 5 |
| **G2 Load test** | k6, 50 concurrent streams against the **mock** provider. Overhead = gateway spans excluding upstream wait, recorded in traces. Numbers in README. | Day 6 |
| **G3 Shadow traffic** | Per route `shadow_model` + sample rate; background copy; agreement / latency / ₹ report. | Only if M1–M8 pass |
| **Bonus MCP / A/B / Hindi PII** | As in v1 of the plan. | Only if time is left |

---

## 6. Data model (Postgres)

```
teams(id, name, token_budget, budget_paise, blocked_topics[], created_at)
api_keys(id, team_id, key_hash, prefix, rpm, created_at, revoked_at)
routes(id, team_id, name, strategy, candidates[], timeout_ms, max_retries,
       cache_enabled, cache_threshold, cache_ttl_s)
config_version(id, version)                       -- bumped on every change, polled by gateways
prompts(id, team_id, name)  prompt_versions(id, prompt_id, version, template, variables, model, params)
prompt_labels(prompt_id, label, version_id)
eval_datasets(id, name, scorer, judge_model)  eval_items(id, dataset_id, input, expected)
eval_runs(id, dataset_id, prompt_versions[], models[], status)
eval_results(run_id, item_id, version, model, output, score, latency_ms, cost_paise, error)
cache_entries(id, team_id, scope, embedding vector(384), response, expires_at)
traces(...)                                       -- partitioned by day, see M7
usage_ledger(id, team_id, request_id, tokens, cost_paise, estimated, ts)  -- durable copy of spend
shop.customers / shop.orders / shop.order_items / shop.refunds
```

---

## 7. Safety and quality
- Keys stored only as SHA-256; shown once; prefix `tmt_`. Every query checks team ownership.
- Secrets only in `.env`; **gitleaks pre-commit from the first commit**.
- Tests: unit (PII, routing, breaker, budgets, pricing, stream restore), integration (docker compose + mock), contract test (their hooks, chaos, `auto`), real-provider smoke test (stream + tool call round trip per provider).

---

## 8. Day-by-day (deadline Sun 27 Dec 11:59 PM IST, we submit by evening)

| Day | Date | Build | Brief items |
|-----|------|-------|-------------|
| 1 | Mon 21 | Repo + folders, gitleaks, docker compose (Postgres, Redis, Caddy), plan docs, first commit, runs locally | setup |
| 2 | Tue 22 | Gateway core: keys, test hooks, mock + OpenAI-compatible adapter (OpenAI, Groq), streaming, tools, routing, fallback, breaker, chaos. **Deploy skeleton to Azure** | M1, M2 |
| 3 | Wed 23 | Anthropic + Gemini adapters, budgets + RPM + accounting, PII + blocked topics + JSON schema, traces → Postgres | M1, M3, M5, M7 |
| 4 | Thu 24 | Cache (exact + semantic), prompt registry, control plane APIs, eval runner | M4, M6 |
| 5 | Fri 25 | Refund agent, admin UI (5 pages) + dashboard | M8, G1, M7 |
| 6 | Sat 26 | Load test, real-provider tests, chaos tests, fixes; G3/bonus only if all green | G2 (+G3) |
| 7 | Sun 27 | README (setup, test logins, feature status, AI usage log), ARCHITECTURE.md, incognito check, submit | submit |

Commit and push every day. README feature-status table updated each evening.

---

## 9. Rules added after the Day 2 code review (22 Dec)

Done on Day 2:
- Mock providers serve only when no real provider has a key.
- Circuit breaker per **model**; half-open probe claimed atomically, only the probe's own result closes it.
- Failure scopes: 400/413/422 → caller; 404/429 → next model; 401/403/5xx/timeout → skip provider (5xx/timeout retried first).
- Streams fall back if no first chunk within 10 s; latency tracked separately for first chunk vs full answer.
- Bounded key cache with 30 s negative cache; DB/Redis timeouts; `data:` SSE lines without a space; Groq `drop_params`.

For Day 3+:
- **Traces**: daily partitions + a DEFAULT partition, partitions created ahead by the trace worker; bounded in-memory queue (drop + count when full), flush on shutdown, `XADD MAXLEN ~ 100000`, `XREADGROUP` + `XAUTOCLAIM`.
- **Budgets**: if `max_tokens` is missing, reserve a capped default (1024) not the model maximum; Redis keys include `YYYY-MM`; rebuild from `usage_ledger` when Redis loses a key.
- **Public link safety**: global daily ₹ cap, clamp `max_tokens`, rate-limit `POST /api/eval/team`.
- **PII**: email and PAN matched before phone/Aadhaar so digits inside an email are not tagged as a phone.
- **VM**: 1 gateway worker (uvloop + httptools), embedding/regex in a thread pool; measure RAM on the VM.

## 10. Open questions
1. "Tool names kept exactly": does another page of the brief list required tool names?
2. If every real provider fails, may the mock answer? Plan: **no** for real teams, only in dev.

## 11. Remaining work, planned 23 Dec (built in this order, one task at a time)

| # | Task | What gets built | Done when |
|---|------|-----------------|-----------|
| 23b | Models keep answering | Add Groq `qwen/qwen3.8-27b` (0.38 s, tools OK) and `gemini-3.1-flash-lite` (1.7 s) — free quotas are per model, so more models = more headroom. Fallback **outside** a team's list tries the fastest models first (not the slowest "best quality" one). Refund agent route uses the fast models. | Demo cases answer while one provider is rate-limited; no 60 s fallbacks |
| 24 | Admin API (M7) | Admin login with `ADMIN_PASSWORD` from `.env` (signed HttpOnly cookie, login rate limit, admin off when unset). Read: overview (requests, error rate, p50/p95 latency and gateway overhead, ₹ spend, cache and fallback rates, time series), spend and health by team, by model (incl. breaker state), trace list (filters + keyset paging) and trace detail. Write: create team, edit budgets / RPM / blocked topics / route policy, create and revoke keys, promote prompts, start evals — through the same stores the team APIs use. One SQL query per panel. | Unit tests for auth and queries; numbers match a hand count on the local stack |
| 25 | Admin UI (G1) | 5 pages — Dashboard, Teams & keys, Routes & policies, Prompts & evals, Traces — as plain ES modules served by Caddy (no build step), same look as the agent page, light/dark, phone-friendly. | Every page works on desktop and phone, checked in a real browser |
| 26 | Load test (G2) | `loadtest/stream_load.py`: 50 concurrent streams on a mock-only stack; gateway overhead p50/p95 read from traces; results in README. | p95 overhead < 50 ms, measured |
| 27 | Bonus | In order, while time lasts: Hindi PII (Devanagari digits, Hindi labels), A/B routing (sticky % split per key), shadow traffic (G3), MCP server. | Each has tests and a line in the feature table |
| 28 | Submit | Global daily ₹ cap for the public link, README (setup, test logins, feature status, AI log), ARCHITECTURE.md (flows, decisions, known limits), live contract run, incognito check. | Brief's checklist all ticked |

Plan review (risks checked before building):
- Admin writes must reach gateways fast: teams, keys and routes already bump `config_version`, which gateways poll every 2 s.
- Admin cookie: HttpOnly, Secure, SameSite=Strict, plus a JSON content type on writes, so other sites can't post with it. Constant-time password check.
- Heavy dashboard queries stay bounded: every query has a time window and a LIMIT and uses the `(team_id, started_at)` index or the BRIN.
- Admin UI without React: no Node build in the image, nothing to compile on the VM, smaller attack surface; the 5 pages still stay one module each.
- Load test with Python + httpx instead of k6: one tool less, and it reads the gateway's own overhead from traces.
- Each task: checks pass → local commit; push and live deploy only on the owner's yes.

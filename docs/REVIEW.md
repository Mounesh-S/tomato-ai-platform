# Plan review — merged from 4 reviewers (21 Dec 2026)

Reviewers: **Codex (GPT)**, **Gemini CLI**, **Claude Sonnet**, and a **web fact-checker** (official docs).
Each read the brief + DECISIONS.md + PLAN.md and attacked it independently.

## A. Everyone agreed (change the plan)

| # | Change | Who said it | Why |
|---|--------|-------------|-----|
| 1 | **Traces in Postgres, not ClickHouse** (keep a writer interface so ClickHouse can come back) | Codex, Gemini, Sonnet, fact-check | ClickHouse wants 16 GB+ and tuning; a 4 GB VM will run out of memory. Brief allows Postgres. One less service. |
| 2 | **Put it online early (day 2), not day 6** | Codex, Sonnet | Live link is required; finding hosting problems on the last day is fatal. |
| 3 | **Cut bonuses until M1–M8 pass**: shadow (G3), MCP, A/B, Hindi PII, AI judge, fancy trace search | Codex, Gemini, Sonnet | 6 days, one developer. Bonus points don't help if a mandatory item fails. |
| 4 | **Fewer admin pages**: Dashboard, Teams/Keys, Policies, Prompts+Promote, Traces | all 3 | UI eats time; judges mostly test the API. |
| 5 | **CPU work off the event loop**: embeddings + PII regex in a thread/executor, model loaded at startup | Codex, Gemini, Sonnet | Otherwise one request freezes all others → 50 ms goal fails. |
| 6 | **Chaos never touches the circuit breaker**, and if every candidate is chaos'd, fall back to *any* other provider | all 3 | Their tests must still succeed and must not break other teams. |
| 7 | **Config reload = pub/sub + a version poll every 1–2 s** | Codex, Sonnet | Pub/sub can lose messages → stale prompt or revoked key still works. |
| 8 | **Budgets: reserve worst case (max_tokens × price) per attempt, integer paise, reservation expires** | Codex, Gemini, Sonnet | Parallel requests and retries can overspend; a crash must not lock budget forever. |
| 9 | **Usage fallback**: if a stream ends without usage, estimate with a tokenizer and mark it `estimated` | Codex, Gemini, Sonnet | Cancelled streams often have no usage chunk. Never record 0. |
| 10 | **PII on every path**: messages, system prompt, tool arguments, tool results, errors, eval data; restore with a stream-safe buffer (placeholder may be split across chunks) | all 3 | Leaks hide in the paths you forget. |
| 11 | **Aadhaar**: redact any 12-digit number starting 2–9 (4-4-4); checksum only adds confidence | Sonnet, Codex, fact-check | Test data may use fake numbers that fail the checksum. |
| 12 | **Trace every request**, including rejected (429, blocked), failed and cancelled ones | Codex, Gemini | Dashboard error rate needs them. |
| 13 | **gitleaks + .env.example + daily commits from day 1** | Sonnet, Codex | Form checks no secrets in history and commits across days. |

## B. Fact-check corrections

- **Model names in the plan are outdated.** Current examples: Anthropic `claude-haiku-5-5` (cheap), `claude-sonnet-5-5` (strong). OpenAI IDs must be re-checked on the pricing page before use. All live in `providers.yaml`.
- **Gemini's OpenAI-compatible API is "beta"**: streamed tool calls can miss `index`/`id`; Gemini 3+ needs `thought_signature` echoed back; `json_schema` output not documented. → small **Gemini quirks layer** + validate JSON on our side.
- **Groq**: `retry-after` only on 429; limits are per organisation; usage may come as `x_groq.usage` → read both. Free tier is very tight → never use real providers for the load test (mock only, as planned).
- **Anthropic stream usage**: merge `message_start.usage` with the *last* `message_delta.usage` (cumulative, don't add up).
- **Always send `stream_options.include_usage: true`** to OpenAI-style providers.
- **pgvector + team filter**: HNSW filters *after* the search, can return nothing. With few teams: plain index on team_id + exact scan, or iterative scan.
- **Embedding latency 5–15 ms is not proven.** Must benchmark on the real VM.
- **Azure for Students**: $100, no card. B2s (4 GB) ≈ $31–33/month. Burstable CPU can throttle during the load test.

## C. Other good ideas

- **Exact-match cache first** (hash of full request, ~0 ms), semantic cache second. Cache key includes route, model, prompt version, params, schema.
- **Don't cache requests that contained PII** (placeholders would mix customers).
- **Streaming fallback**: switch provider only before the first byte; after that, send an error event + `[DONE]`.
- **Circuit breaker shared in Redis** across workers (or document per-worker); need a minimum request count before opening.
- **Traces via in-memory queue → batch XADD**, so Redis hiccups never slow a request.
- **Eval runner**: bounded concurrency, temperature 0, judge model different from tested model, store raw outputs, cache bypass.
- **Agent safety rules live in tool code** (refund limit, idempotency), not only in the prompt.
- **Disable hidden SDK retries** inside adapters; one overall deadline per request + a first-byte timeout for streams.

## D. Where reviewers disagreed

| Topic | View | Our pick |
|-------|------|----------|
| Providers | Codex: start with 2 (OpenAI + Groq). Others: keep 4. | Build 2 first (day 2), add Anthropic + Gemini day 3. Design stays generic. |
| Cache store | Gemini: in-memory / Redis vectors. Others: keep pgvector. | Keep pgvector, exact scan per team; measure; switch only if slow. |
| JSON + stream | Gemini: stream-parse JSON. Others: buffer. | Buffer (simple, correct); only for schema requests. |
| Hosting | Gemini: B2s fine. Sonnet/fact-check: tight. | B2s works once ClickHouse is gone; check RAM on day 2. |

## E. Still open (only you can answer)

1. "Tool names kept exactly": does another page of the brief list required agent/MCP tool names?
2. If every real provider fails, may the mock answer? (All reviewers: decide on purpose. Suggestion: no.)

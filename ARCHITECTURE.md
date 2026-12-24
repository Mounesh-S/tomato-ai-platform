# Architecture

One OpenAI-compatible gateway in front of several LLM providers, with the controls a company needs when
40 teams share it: per-team keys, routing and fallback, budgets, caching, guardrails, versioned prompts,
evals, traces, A/B and shadow tests. Every decision with its reason is in [docs/DECISIONS.md](docs/DECISIONS.md).

## Diagram

```
                         one public URL (Caddy: HTTPS, security headers, 10 MB body limit)
      /v1/*            /api/*              /admin/*            /agent*             /mcp
        │                 │                    │                   │                 │
        ▼                 ▼                    ▼                   ▼                 ▼
  ┌───────────┐   ┌───────────────┐   ┌────────────────┐   ┌──────────────┐   ┌────────────┐
  │  GATEWAY  │   │ CONTROL PLANE │   │ ADMIN UI       │   │ REFUND AGENT │   │ MCP SERVER │
  │ hot path  │   │ prompts, evals│   │ static files,  │   │ tool loop on │   │ 7 read-only│
  │           │   │ admin API,    │   │ strict CSP,    │   │ a mock shop, │   │ tools,     │
  │           │   │ eval hooks    │   │ calls /api     │   │ calls /v1    │   │ bearer key │
  └─┬───┬───┬─┘   └───────┬───────┘   └────────────────┘   └──────┬───────┘   └─────┬──────┘
    │   │   │             │                                       │ (through the     │ reader role,
    │   │   │             │                                       │  gateway only)   │ read-only
    │   │   └─────────────┼──────────── config version poll ──────┼──────────────────┤
    │   │                 ▼                                       ▼                  ▼
    │   │        ┌──────────────────────────────────────────────────────────────────────┐
    │   │        │ POSTGRES 17 + pgvector: teams, keys, routes, ledger, traces, cache,   │
    │   │        │ prompts, evals, A/B and shadow tests, mock shop                       │
    │   │        └──────────────────────────────────▲───────────────────────▲───────────┘
    │   │                                           │ batch insert          │ queued runs
    │   ▼                                    ┌──────┴───────┐        ┌──────┴──────┐
    │ ┌───────┐  Redis Stream "traces" ─────►│ TRACE WORKER │        │ EVAL RUNNER │──► /v1 (gateway)
    │ │ REDIS │                              └──────────────┘        └─────────────┘
    │ │ rate limits, budget counters, breaker state, platform spend, trace stream
    │ └───────┘
    ▼
  Groq · Gemini (real)   ·   mock-alpha · mock-beta (load tests, CI)   ·   OpenAI, Anthropic (configured, no keys)
```

Two Docker networks: `edge` (Caddy and the services) and `backend` (internal: no internet, no host ports;
Postgres and Redis live only here). Containers run as non-root, read-only, with all capabilities dropped.

## A request, step by step

`POST /v1/chat/completions` goes through one `ChatCompletionFlow`:

1. **Key → team.** A key that doesn't have our keys' shape is refused at once; otherwise its SHA-256 is looked
   up (cached per gateway, cleared when the config version changes). Unknown keys are remembered for 30 s in a
   separate small list, so repeats skip Postgres and a flood of made-up keys can't push real teams out of memory.
2. **Route.** `X-Tomato-Route` picks a named route; otherwise an A/B test may send this user to route B
   (sticky hash of the `user` field, session or key). `"model": "auto"` or an unknown model follows the route.
3. **Prompt.** `X-Tomato-Prompt: name@label` pulls a versioned prompt from the registry; its params are defaults.
4. **Guardrails.** Blocked topics → 400. PII (email, phone, Aadhaar, PAN, Hindi digits and Hindi-labelled
   names and addresses) is swapped for placeholders like `[PHONE_1]`; the mapping lives only in this request.
5. **Budget.** The platform's daily ₹ cap, then one Redis Lua script: per-key RPM, then the team's monthly
   token and ₹ budgets: the prompt must fit and the worst case is held, so parallel requests can't slip past. → 429.
6. **Cache.** Exact repeat (hash) first, then same meaning (local bge-small embedding + pgvector) within the
   route's threshold. Never for PII, chaos tests, tools or high temperature. Skipped quietly when busy.
7. **Providers.** The planner orders the route's models by strategy (cheapest, fastest by each gateway's recent
   average latency, an EWMA with smoothing 0.2, or best quality); the executor tries them in order with retries, backoff, a per-model circuit breaker shared
   in Redis, and `X-Tomato-Chaos: fail-provider=<name>` simulating an outage.
8. **Answer.** JSON-schema answers are checked and repaired once; placeholders are restored, also across
   stream chunks; the real cost is settled and written to the ledger; the trace goes to a Redis stream.
9. **After.** A shadow test may replay the masked request to a second model in the background.

## Walkthroughs

**Groq goes down mid-demo.** Its attempts fail (or the chaos header fakes it), the executor moves to the
next model in the route, then to models outside the route (fastest first). After repeated failures the
breaker opens for that model in Redis, so every gateway skips it at once; one probe request later tests it
again. The trace lists every attempt; the dashboard's model table shows the breaker.

**A team hits its budget.** Each request holds its worst case (prompt + longest allowed answer, × `n`, at the
price of the model planned first) before it runs. It is refused with 429 `budget_exceeded` when the month's
budget is used up or its prompt alone would not fit (`Retry-After`: next month), or when requests still running
hold the rest (`Retry-After`: 2 s). Only the answer's length can run over, by at most one answer. If Redis loses
the counters, they are rebuilt from the Postgres ledger before deciding.

**Promote a prompt without a deploy.** A new version is added, an eval run compares v1 and v2 on a dataset
(exact, JSON-field or AI-judge scoring) and marks the best; `PUT /api/prompts/{name}/labels/production` moves
the label. The label change bumps the config version, and every gateway drops its cached prompt on the next
poll (2 s).

**A customer asks for a refund.** The agent page calls the refund agent, which talks to models only through
the gateway with its own team and key. Money rules are in code, not in the prompt: it checks eligibility,
refunds at most once per order (database constraint), escalates anything over ₹5,000 to a human, and its
steps stream live to the page.

## Data model

| Table | Holds |
|---|---|
| `teams`, `api_keys` | Team limits (₹ and token budgets, blocked topics); key hashes only, with per-key RPM |
| `routes` | Named routes per team: strategy, candidate models, timeout, retries, cache settings |
| `route_experiments` | One A/B test per team: route B and its share |
| `shadow_tests`, `shadow_results` | One shadow model per team; numbers per shadowed request (never answers) |
| `config_version` | One number; triggers bump it on any config change, gateways poll it |
| `usage_ledger` | One row per answered request: tokens and ₹ (millionths of a rupee); source of truth for spend |
| `traces` | One row per request: route, A/B side, attempts (JSON), latency, first token, gateway overhead, cost, cache, PII count, prompt version |
| `cache_entries` | Answer per team, exact hash, scope hash, question embedding (pgvector), expiry |
| `prompts`, `prompt_versions`, `prompt_labels` | Versioned prompts; labels like `production` point at a version |
| `eval_datasets`, `eval_items`, `eval_runs`, `eval_results` | Datasets, queued runs (versions × models) and per-item scores |
| `shop_*` | The refund agent's mock shop: customers, orders, items, refunds, escalations |

Redis holds only things that can be rebuilt or may be lost: RPM windows, budget counters and reservations,
breaker state, the platform's daily spend, and the trace stream.

## Trade-offs

| Choice | Instead of | Why |
|---|---|---|
| Traces in Postgres behind a `TraceWriter` | ClickHouse | One database to run; the interface lets a column store replace it later |
| Redis stream between gateway and trace worker | Writing traces inline | Tracing never slows or fails a request; batches insert efficiently |
| Exact cache in Postgres | Redis | Redis runs `noeviction` for limits; answers would compete with them for memory |
| Local embedding model | An embedding API | No cost, no data leaving the box; ~6 ms CPU, guarded so bursts skip it |
| Budget reservations in a Lua script | Check-then-add | Atomic under parallel requests across gateways |
| Plain ES modules for the admin UI | React + build step | Nothing to compile on the VM; strict CSP with no inline code |
| Static bearer token for MCP | OAuth | Small surface for a read-only tool set; the database role is the real limit |
| Word-overlap agreement for shadows | Embedding similarity | Keeps the embedding model free for the cache, which real requests wait on |
| Regex PII with Hindi labels | An NER model | Fast and predictable on the hot path; misses unlabelled names (below) |

## Short answers

**Where does the hot path end?** When the caller has the answer: the last byte of the JSON, or the stream's
`[DONE]`. Everything after it runs in the background and can't slow the reply: settling the budget in Redis,
the ledger row (batched, retried on failure), the trace (an in-memory queue flushed to a Redis stream every
half second), the shadow call, and saving a streamed answer to the cache. A non-streamed answer is saved to
the cache before the reply, so a repeat sent the moment it arrives already hits.

**How does the circuit breaker open and close?** One breaker per model, kept in Redis so every gateway worker
sees the same state. It opens when, within 30 s, at least 5 calls were made and half or more failed. Only
provider faults count: a 400 caused by the request itself counts as a success, because the provider is fine.
After 30 s open, a Lua script lets exactly one probe call through (half-open). Only that probe's own result
decides: success closes the breaker and clears the counts, failure opens it for another 30 s. A probe that
never reports back is replaced after 30 s. The hot path reads a local copy of the states, refreshed every
0.5 s, and touches Redis only to claim a probe or record a result.

**How does the cache avoid a wrong answer?**
- It is per team, and the key includes the route, the model asked for, every setting that changes the answer
  and the whole conversation before the last question.
- A same-meaning hit also needs the question's numbers, IDs, negations and opposite words (on/off, नहीं …) to
  match exactly: "refund order 1042" never gets the answer for 1043, "turn off 2FA" never gets "turn on".
- It never stores or serves: requests with personal data, chaos tests, tools or tool results, `n` > 1,
  temperature above 0.7, errors, or answers that failed their JSON schema.
- The similarity threshold and the TTL are set per route; `X-Tomato-Cache` (`exact_hit`, `semantic_hit` or `miss`)
  shows which happened, and the trace records it.

**What breaks first at 10× traffic?** The semantic cache's embedding CPU on the gateways, then the single
Redis, then dashboard queries on `traces`: details and next steps below.

## At 10× traffic

What gives first, and the next step for each:

1. **Gateway CPU on the semantic cache.** Each new question costs ~6 ms of embedding CPU, and the meaning
   search scans the team's rows without a vector index. The burst guard already skips it under load; next are
   more gateway replicas and an HNSW index on `cache_entries` once teams hold many entries.
2. **One Redis.** Every request touches it (RPM, budgets, breaker, trace stream). It is fast, but it is a single
   point of failure: next is a managed Redis with a replica.
3. **Dashboard queries on `traces`.** p50/p95 use `percentile_cont` over raw rows, which slows as the table grows.
   The trace worker writes through a `TraceWriter` interface, so ClickHouse (or rollup tables) can take over
   without touching the gateway. Postgres connections come next, with PgBouncer.

## Security

- Secrets only in `.env` (never committed; gitleaks on every commit). Keys are stored as SHA-256 hashes.
- Postgres: the app login can read and write rows, never change the schema; migrations run as the owner.
  The MCP server switches every connection to `tomato_reader`: SELECT on a few tables, read-only, no keys.
- Admin console: off without `ADMIN_PASSWORD`; HMAC-signed HttpOnly, Secure, SameSite=Strict cookie; every
  call needs `X-Tomato-Admin: 1` (CSRF); 10 logins per 10 minutes per address; strict CSP.
- Public demo guard: a platform-wide daily ₹ cap, the agent's own budget and 60 messages per hour per visitor.

## Known limits

- PII: names and addresses are caught only after a label ("मेरा नाम …", "पता: …"); a model can't compute on a
  masked value (asked for "the last four digits" of a masked phone, it can't know them).
- Semantic cache: small embeddings barely see negation or opposites. Numbers, IDs, negations and a list of
  opposite words (on/off, enable/disable, safe/unsafe, approve/reject, Hindi नहीं/मत/बंद/चालू) must match
  exactly before two questions are compared; an opposite outside that list can still slip through.
- The platform cap is soft: requests already running finish, so a day can end slightly over.
- One VM: no high availability. Gateways are stateless, so more replicas behind Caddy is the next step;
  PgBouncer comes with them.
- Free-tier provider keys: per-model daily and per-minute quotas; the router spreads load across models.

# Code review — 4 independent reviewers (23 Dec 2026)

Reviewers: Codex (GPT), Gemini CLI, Claude Sonnet, Claude Fable. Each started from a clean checkout of `35fe738`
with no context; Sonnet and Fable also attacked a mock-only copy of the stack (~630 requests). Every item below
was re-checked in the code before being listed. Full reports were kept outside the repo.

Scores (coverage / code / efficiency / security / tests / docs): Sonnet 8.5/8/6/4/7/8, Fable 9/8/8/5/6/8,
Codex 8/8/7/7/7/7, Gemini 10/10/9/10/9/10 (too generous: it missed every issue below).

## Fixed on 23 Dec (each re-tested on the mock stack, with unit tests that fail on the old code)

| # | Problem (verified how) | Where | Fix |
|---|---|---|---|
| 1 | A client JSON schema `$ref` makes the gateway fetch URLs and read local JSON files, the content leaks in the 422, and a slow URL freezes every request (reproduced: file read) | `guardrails/response_format.py` | Empty `referencing.Registry`, 400 on non-`#` refs, time limit on validation |
| 2 | One 32 KB message freezes the gateway for ~4 s: two regexes are quadratic (reproduced: 3.4 s + 0.6 s) | `caching/cache_key.py:14`, `pii_redaction.py` EMAIL | Bounded repeats, cap the text the cache looks at |
| 3 | Bad types (`"n":"5"`, `tools:"x"`) give a plain 500 and the next caller gets 502 (reproduced: TypeError) | `chat_request.py`, `api/chat_completions.py` | Validate types → 400; OpenAI-shaped 500 for anything unexpected |
| 4 | A hanging provider never falls back: 30 s × 3 tries uses the whole 90 s deadline → 504 (code) | `fallback_executor.py`, settings | Don't retry a timeout on the same model; give each remaining model a share of the deadline |
| 5 | Budgets: one request can overshoot (₹1.10 on ₹0.01), and the hold uses the priciest model of all, so small budgets get false 429s with a month-long Retry-After (code + live) | `usage_limiter.py:53`, `usage_accounting.py:40` | Reject if this request doesn't fit; reserve at the route's models; short Retry-After when only holds block; count `n` |
| 6 | Cache serves the opposite answer ("turn on 2FA" for "turn off") (live, both testers) | `cache_key.py` | Treat negation and on/off words like numbers: they must match |

## Should fix (small) — all fixed on 23 Dec

#7 keeps one deliberate rule: system messages are the team's own instructions and are not checked (DECISIONS 41).
#8 hashes `user` per team and drops `metadata`; tool descriptions are the developer's text and stay as they are.

| # | Problem | Where |
|---|---|---|
| 7 | Blocked topics check only user messages, no Unicode clean-up (zero-width space slips past) | `blocked_topics.py:21` |
| 8 | The `user` field and tool descriptions go to providers unmasked; only messages are redacted | `pii_redaction.py:88`, `chat_flow.py` |
| 9 | Card numbers and UPI ids not masked; a spaced card is half-masked as Aadhaar | `pii_redaction.py` |
| 10 | Eval runner dies for good on one DB error (`create_run_key` outside the try) | `eval_runner.py:62` |
| 11 | `TOMATO_ALLOW_CHAOS` never reaches the containers | `docker-compose.yml` |
| 12 | MCP allowed hosts fixed to port 8080 | `tomato_mcp/main.py:21` |
| 13 | Random bad keys each hit Postgres (only repeated ones are cached); ARCHITECTURE overstates this | `team_lookup.py:100` |
| 14 | Cut-off streams (no finish reason) count as complete and get cached | `openai_compatible.py`, `chat_flow.py` |
| 15 | Ledger batch dropped on a DB error | `usage_ledger.py` |
| 16 | Admin cookie still works after logout; successful logins use up the login limit | `admin_auth.py` |

## Bigger (medium effort)

| # | Problem |
|---|---|
| 17 | All services share one read-write DB login and one Redis user (refund agent, workers, MCP) |
| 18 | A team's chat key can also add/promote prompts and queue eval runs: no key scopes |
| 19 | Refund agent never checks who is asking: any order number shows contact details and can be refunded |
| 20 | Route `candidates` are a preference, not a limit: any key can reach the priciest model |
| 21 | No unit tests for the chat flow itself; contract tests skip without a stack |
| 22 | No retention for traces, ledger, shadow rows |

## Claims checked and dropped

- Codex: "`POST /api/eval/team` missing" — it is in the control plane; the contract suite calls it.
- Codex: "cache can replay tool calls" — `is_cacheable` skips tools, tool messages and `n > 1`.
- Gemini: "embedding blocks the event loop" — it runs on its own thread with a burst guard.

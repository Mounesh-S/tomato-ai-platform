# Submission

## 3-line summary (form field, max 600 characters)

Tomato AI Platform: an OpenAI-compatible LLM gateway (Python, FastAPI, Postgres+pgvector, Redis) with per-team keys, cost/speed/quality routing, retries, fallback, a shared circuit breaker and chaos header, ₹/token budgets, semantic cache, PII masking (incl. Hindi), JSON repair, versioned prompts with evals, and full traces.
An admin console, A/B and shadow tests, a read-only MCP server and a refund agent that uses only the gateway sit on top.
Measured: 50 streams with gateway overhead p95 of 26 ms; live on Azure.

## Checklist

- [ ] Public repo, commits across 5 days, no secrets in history (gitleaks)
- [ ] Live link works in incognito: /v1, /api/eval/team, /api/eval/providers, /admin/, /agent, /mcp
- [ ] Contract suite passes against the live link
- [ ] README: setup, .env.example, test logins, feature status, AI usage log
- [ ] ARCHITECTURE.md: diagram, data model, trade-offs
- [ ] Test logins in the README (the form has no private field); judge-only admin password, changed after judging

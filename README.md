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

How to run the services is added here as they are built.

## AI usage log

| Date | Tool | Used for |
|------|------|----------|
| 2026-12-21 | Claude Code | Planning and architecture decisions |
| 2026-12-21 | Codex, Gemini CLI, Claude Sonnet | Independent reviews of the plan ([docs/REVIEW.md](docs/REVIEW.md)) |

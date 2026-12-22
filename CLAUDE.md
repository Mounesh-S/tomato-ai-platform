# Coding rules for this repo (all AI agents and humans)

Owner's rule: **code must be very structured, generic and efficient; comments only where needed.** Follow it completely.

## Structured
- One responsibility per module. Gateway steps (auth, limits, guardrails, cache, routing, providers, accounting, tracing) each live in their own module.
- Shared logic lives in `libs/common`. Never copy code between services.
- Names say what the thing is or does: `apply_pending_migrations`, `postgres_pool`, `is_healthy`. No short or vague names (`res`, `conn`, `m`, `data`, `handle`).
- Typed everywhere: type hints, Pydantic models for request/response, dataclasses for internal data.
- Config (models, prices, providers, defaults) lives in `config/` or env, never hard-coded in logic.

## Generic
- Program to small interfaces (`Protocol`), e.g. one `ProviderAdapter`, one `TraceWriter`, one `Scorer`. New provider/scorer/store = new class or config entry, no edits to callers.
- Registries over `if/elif` chains on names.
- Use a class when data and the actions on it belong together (a connection, a check, a provider). Use a plain function for one simple step.
- Extending means adding a new class, never editing the code that uses it.

## Efficient
- Hot path: no blocking calls in `async def`; CPU work (embeddings, big regex) goes to an executor.
- No database call per request where a cache works; reuse connection pools and HTTP clients.
- Batch I/O (traces, inserts). Precompile regexes. Use `orjson`.
- Measure before claiming speed.

## Comments
- Only where the code cannot say it: the *why*, a non-obvious rule, an external quirk (e.g. a provider bug).
- Keep them small and neat: one short, clear line.
- No comments that restate the code, no section-header comments, no filler docstrings, no commented-out code.

## Process
- Plans and decisions: `docs/PLAN.md`, `docs/DECISIONS.md`; work order: `docs/TASKS.md`.
- One task at a time: explain → build → stage only that task's files → owner reviews → commit → push only on the owner's yes.
- Commit messages: one plain, human sentence (e.g. "Add circuit breaker shared through redis"). No tool names, no trailers.
- Secrets only in `.env`; gitleaks runs on every commit.
- Before staging, all must pass: `uv run ruff format .`, `uv run ruff check .`, `uv run mypy libs/common/src services/*/src apps/*/src`.

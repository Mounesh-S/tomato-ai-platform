import uuid

import asyncpg
import httpx

from tomato_common.api_keys import IssuedKey, issue_api_key
from tomato_common.settings import Settings

PROMPT_NAME = "refund-agent"
SYSTEM_PROMPT = """You are Tomato's refund assistant. Today is {{today}}.
- Only act on the order number the customer gave or that a tool returned; never guess another one.
- Before deciding anything, call check_refund_eligibility: it also returns the order's items and status,
  so call lookup_order only when the customer asks about an order without wanting a refund.
- When the rules allow it and no human approval is needed, call issue_refund straight away; don't ask to confirm.
- Only say a refund is done after issue_refund returns refunded: true.
- When a refund needs human approval, call escalate_to_human and tell the customer a person will follow up.
- If the customer has no order number, ask for it, or find their orders with list_customer_orders by phone.
- Pick the refund reason from: damaged, wrong_item, not_working, late_delivery, changed_mind.
- Keep replies short, kind and plain.
When you answer the customer (not calling a tool), reply only with JSON:
{"reply": "<message to the customer>",
 "decision": "refunded" | "escalated" | "denied" | "needs_more_info" | "answered"}"""

UPSERT_TEAM = """
INSERT INTO teams (name, budget_paise) VALUES ($1, $2)
ON CONFLICT (name) DO UPDATE SET budget_paise = EXCLUDED.budget_paise
RETURNING id
"""
UPSERT_ROUTE = """
INSERT INTO routes (team_id, name, strategy, candidates, timeout_ms, max_retries,
                    cache_enabled, cache_threshold, cache_ttl_s)
VALUES ($1, 'default', $2, $3, $4, $5, false, $6, $7)
ON CONFLICT (team_id, name) DO UPDATE SET strategy = EXCLUDED.strategy, candidates = EXCLUDED.candidates
"""
REVOKE_TEAM_KEYS = "UPDATE api_keys SET revoked_at = now() WHERE team_id = $1 AND revoked_at IS NULL"


class AgentSetup:
    # The agent is a customer of the platform like any other team: its own team, budget and key.
    def __init__(self, postgres_pool: asyncpg.Pool, settings: Settings) -> None:
        self._postgres_pool = postgres_pool
        self._settings = settings

    async def prepare(self) -> IssuedKey:
        team_id = await self._ensure_team()
        # Keys from earlier starts are revoked: only this process's in-memory key works.
        await self._postgres_pool.execute(REVOKE_TEAM_KEYS, team_id)
        api_key = await issue_api_key(self._postgres_pool, team_id, self._settings.refund_agent_rpm)
        await self._ensure_prompt(api_key.plain_key)
        return api_key

    async def revoke(self, api_key: IssuedKey) -> None:
        await self._postgres_pool.execute("UPDATE api_keys SET revoked_at = now() WHERE id = $1", api_key.key_id)

    async def _ensure_team(self) -> uuid.UUID:
        settings = self._settings
        async with self._postgres_pool.acquire() as connection, connection.transaction():
            team_id: uuid.UUID = await connection.fetchval(
                UPSERT_TEAM, settings.refund_agent_team, round(settings.refund_agent_budget_inr * 100)
            )
            await connection.execute(
                UPSERT_ROUTE,
                team_id,
                settings.refund_agent_strategy,
                settings.refund_agent_models,
                settings.default_route_timeout_ms,
                settings.default_route_max_retries,
                settings.default_cache_threshold,
                settings.default_cache_ttl_s,
            )
        return team_id

    async def _ensure_prompt(self, plain_key: str) -> None:
        # Saved through the control plane like any team would; later edits are promoted there, not here.
        headers = {"Authorization": f"Bearer {plain_key}"}
        async with httpx.AsyncClient(base_url=self._settings.control_plane_internal_url, timeout=10) as client:
            existing = await client.get(f"/api/prompts/{PROMPT_NAME}", headers=headers)
            if existing.status_code == 404:
                created = await client.post(
                    f"/api/prompts/{PROMPT_NAME}/versions",
                    headers=headers,
                    json={
                        "messages": [{"role": "system", "content": SYSTEM_PROMPT}],
                        # Thinking off: the rules live in the tools, and it makes each step about twice as fast.
                        "params": {"temperature": 0, "reasoning_effort": "none"},
                        "note": "first version",
                    },
                )
                created.raise_for_status()
            else:
                existing.raise_for_status()

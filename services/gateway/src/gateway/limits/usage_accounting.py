from typing import Any

from gateway.limits.platform_spend_cap import PlatformSpendCap
from gateway.limits.token_usage import TokenUsage, estimate_prompt_tokens
from gateway.limits.usage_ledger import LedgerRow, UsageLedger
from gateway.limits.usage_limiter import Reservation, SpendHold, UsageLimiter
from gateway.team_lookup import TeamContext
from tomato_common.provider_catalog import ModelConfig


class UsageAccounting:
    # Reserves a request's worst-case cost before it runs and records the real cost after.
    def __init__(
        self,
        usage_limiter: UsageLimiter,
        usage_ledger: UsageLedger,
        platform_spend_cap: PlatformSpendCap,
        usd_to_inr: float,
        default_completion_tokens: int,
        max_reserved_completion_tokens: int,
    ) -> None:
        self._usage_limiter = usage_limiter
        self._usage_ledger = usage_ledger
        self._platform_spend_cap = platform_spend_cap
        self._usd_to_inr = usd_to_inr
        self._default_completion_tokens = default_completion_tokens
        self._max_reserved_completion_tokens = max_reserved_completion_tokens

    async def reserve(
        self, request_id: str, team: TeamContext, chat_body: dict[str, Any], planned_models: list[ModelConfig]
    ) -> Reservation:
        await self._platform_spend_cap.check()
        return await self._usage_limiter.reserve(request_id, team, self.spend_hold(chat_body, planned_models))

    def spend_hold(self, chat_body: dict[str, Any], planned_models: list[ModelConfig]) -> SpendHold:
        prompt_tokens = estimate_prompt_tokens(chat_body)
        requested_tokens = chat_body.get("max_completion_tokens") or chat_body.get("max_tokens")
        # A huge max_tokens would lock the team's whole budget until it settles, so cap the hold.
        tokens_per_choice = min(
            requested_tokens or self._default_completion_tokens, self._max_reserved_completion_tokens
        )
        completion_tokens = tokens_per_choice * (chat_body.get("n") or 1)
        # Priced at the model planned first, the one that answers unless it fails; a fallback settles at its own price.
        first_model = planned_models[0] if planned_models else None
        prompt_micro_inr = first_model.cost_micro_inr(prompt_tokens, 0, self._usd_to_inr) if first_model else 0
        worst_case_micro_inr = (
            first_model.cost_micro_inr(prompt_tokens, completion_tokens, self._usd_to_inr) if first_model else 0
        )
        return SpendHold(prompt_tokens, prompt_micro_inr, prompt_tokens + completion_tokens, worst_case_micro_inr)

    def settle(self, reservation: Reservation, model: ModelConfig, token_usage: TokenUsage) -> int:
        cost_micro_inr = model.cost_micro_inr(
            token_usage.prompt_tokens, token_usage.completion_tokens, self._usd_to_inr
        )
        self._usage_limiter.settle_in_background(reservation, token_usage.total_tokens, cost_micro_inr)
        self._platform_spend_cap.add_in_background(cost_micro_inr)
        team = reservation.team
        self._usage_ledger.record(
            LedgerRow(
                team_id=team.team_id,
                api_key_id=team.api_key_id,
                request_id=reservation.request_id,
                provider=model.provider,
                model_id=model.id,
                prompt_tokens=token_usage.prompt_tokens,
                completion_tokens=token_usage.completion_tokens,
                cost_micro_inr=cost_micro_inr,
                usage_estimated=token_usage.estimated,
            )
        )
        return cost_micro_inr

    def release(self, reservation: Reservation) -> None:
        self._usage_limiter.release(reservation)

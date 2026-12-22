import time
from dataclasses import dataclass
from typing import Any

import httpx
import orjson

MAX_ERROR_LENGTH = 300


@dataclass(frozen=True, slots=True)
class GatewayAnswer:
    text: str | None
    latency_ms: float
    cost_micro_inr: int
    answering_model: str | None
    error: str | None = None


class GatewayClient:
    # Evals go through the gateway like any app, so they measure what production really does.
    def __init__(self, base_url: str, timeout_s: float) -> None:
        self._http_client = httpx.AsyncClient(base_url=base_url, timeout=timeout_s)

    async def close(self) -> None:
        await self._http_client.aclose()

    async def ask(
        self,
        api_key: str,
        session_id: str,
        model: str,
        *,
        prompt_reference: str | None = None,
        prompt_variables: dict[str, Any] | None = None,
        messages: list[dict[str, Any]] | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> GatewayAnswer:
        headers = {
            "Authorization": f"Bearer {api_key}",
            "X-Tomato-Session": session_id,
            # A saved answer would hide what the model does today.
            "X-Tomato-Cache": "bypass",
        }
        if prompt_reference:
            headers["X-Tomato-Prompt"] = prompt_reference
        body = {
            "model": model,
            "messages": messages or [],
            "prompt_variables": prompt_variables or {},
            **(extra_body or {}),
        }
        started_s = time.perf_counter()
        try:
            response = await self._http_client.post("/v1/chat/completions", content=orjson.dumps(body), headers=headers)
        except httpx.HTTPError as error:
            return GatewayAnswer(None, elapsed_ms(started_s), 0, None, f"gateway unreachable: {type(error).__name__}")
        latency_ms = elapsed_ms(started_s)
        cost_micro_inr = int(response.headers.get("X-Tomato-Cost-Micro-Inr") or 0)
        answering_model = response.headers.get("X-Tomato-Model") or None
        try:
            reply = orjson.loads(response.content)
        except orjson.JSONDecodeError:
            reply = {}
        if response.status_code != 200:
            message = str((reply.get("error") or {}).get("message") or f"HTTP {response.status_code}")
            return GatewayAnswer(None, latency_ms, cost_micro_inr, answering_model, message[:MAX_ERROR_LENGTH])
        choices = reply.get("choices") or [{}]
        text = (choices[0].get("message") or {}).get("content")
        return GatewayAnswer(text, latency_ms, cost_micro_inr, answering_model)


def elapsed_ms(started_s: float) -> float:
    return (time.perf_counter() - started_s) * 1000

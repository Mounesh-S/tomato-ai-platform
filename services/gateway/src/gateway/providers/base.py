from collections.abc import AsyncGenerator
from enum import StrEnum
from typing import Any, Protocol

from tomato_common.provider_catalog import ModelConfig

ChatBody = dict[str, Any]
ChunkStream = AsyncGenerator[ChatBody, None]


class FailureScope(StrEnum):
    CLIENT = "client"  # the request itself is wrong: every provider would reject it
    MODEL = "model"  # only this model is unavailable (unknown, rate limited): try another model
    PROVIDER = "provider"  # the whole provider is unusable right now: skip all its models


CLIENT_ERROR_STATUSES = frozenset({400, 413, 422})
# 503 too: Gemini and OpenAI send it for one overloaded model while the provider's other models still answer.
MODEL_ERROR_STATUSES = frozenset({404, 429, 503})
# One more try on the same model may succeed after these.
TRANSIENT_STATUSES = frozenset({408, 409, 425, 500, 502, 503, 504, 529})


class ProviderError(Exception):
    # status_code is None for network errors, timeouts and unreadable replies.
    def __init__(
        self,
        provider_name: str,
        message: str,
        status_code: int | None = None,
        retry_after_s: float | None = None,
        *,
        model_failed: bool = False,
        timed_out: bool = False,
    ) -> None:
        super().__init__(message)
        self.provider_name = provider_name
        self.status_code = status_code
        self.retry_after_s = retry_after_s
        # True when the model produced a bad answer, even if the provider labels it a 400.
        self.model_failed = model_failed
        self.timed_out = timed_out

    @property
    def scope(self) -> FailureScope:
        if self.model_failed:
            return FailureScope.MODEL
        if self.status_code in CLIENT_ERROR_STATUSES:
            return FailureScope.CLIENT
        if self.status_code in MODEL_ERROR_STATUSES:
            return FailureScope.MODEL
        return FailureScope.PROVIDER

    @property
    def is_transient(self) -> bool:
        return self.status_code is None or self.status_code in TRANSIENT_STATUSES


class ProviderAdapter(Protocol):
    name: str

    async def complete(self, chat_body: ChatBody, model: ModelConfig, timeout_s: float) -> ChatBody: ...

    # Yields OpenAI "chat.completion.chunk" dicts; the last one carries usage and no choices.
    def stream(self, chat_body: ChatBody, model: ModelConfig, timeout_s: float) -> ChunkStream: ...

    async def close(self) -> None: ...

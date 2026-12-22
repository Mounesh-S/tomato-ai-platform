from collections.abc import AsyncGenerator
from typing import Any, Protocol

from tomato_common.provider_catalog import ModelConfig

ChatBody = dict[str, Any]
ChunkStream = AsyncGenerator[ChatBody, None]


class ProviderError(Exception):
    # status_code is None for network errors, timeouts and unreadable replies.
    def __init__(
        self,
        provider_name: str,
        message: str,
        status_code: int | None = None,
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(message)
        self.provider_name = provider_name
        self.status_code = status_code
        self.retry_after_s = retry_after_s


class ProviderAdapter(Protocol):
    name: str

    async def complete(self, chat_body: ChatBody, model: ModelConfig, timeout_s: float) -> ChatBody: ...

    # Yields OpenAI "chat.completion.chunk" dicts; the last one carries usage and no choices.
    def stream(self, chat_body: ChatBody, model: ModelConfig, timeout_s: float) -> ChunkStream: ...

    async def close(self) -> None: ...

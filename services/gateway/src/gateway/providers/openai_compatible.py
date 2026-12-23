from collections.abc import AsyncIterator
from typing import Any

import httpx
import orjson

from gateway.providers.base import ChatBody, ChunkStream, ProviderError
from tomato_common.provider_catalog import ModelConfig, ProviderConfig

MAX_ERROR_MESSAGE_LENGTH = 300
JSON_HEADERS = {"Content-Type": "application/json"}


async def read_sse_data(lines: AsyncIterator[str]) -> AsyncIterator[str]:
    # Some providers write "data:{...}" without the space, so strip after the colon.
    async for line in lines:
        if line.startswith("data:"):
            yield line[len("data:") :].strip()


def retry_after_seconds(headers: httpx.Headers) -> float | None:
    try:
        return float(headers["retry-after"])
    except (KeyError, ValueError):
        return None


def provider_error_message(raw_body: bytes) -> str:
    try:
        error = orjson.loads(raw_body).get("error")
        message = error.get("message") if isinstance(error, dict) else error
    except (orjson.JSONDecodeError, AttributeError):
        message = None
    return str(message or raw_body.decode(errors="replace"))[:MAX_ERROR_MESSAGE_LENGTH]


def provider_error_code(raw_body: bytes) -> str | None:
    try:
        error = orjson.loads(raw_body).get("error")
    except (orjson.JSONDecodeError, AttributeError):
        return None
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) else None


def with_thought_signatures(messages: list[Any], placeholder: str) -> list[Any]:
    # Earlier tool calls from another model have no signature, which Gemini refuses without this stand-in.
    signed_messages = []
    for message in messages:
        tool_calls = message.get("tool_calls") if isinstance(message, dict) else None
        if isinstance(tool_calls, list) and any(not has_thought_signature(call) for call in tool_calls):
            message = {
                **message,
                "tool_calls": [
                    call
                    if has_thought_signature(call) or not isinstance(call, dict)
                    else {**call, "extra_content": {"google": {"thought_signature": placeholder}}}
                    for call in tool_calls
                ],
            }
        signed_messages.append(message)
    return signed_messages


def has_thought_signature(tool_call: object) -> bool:
    if not isinstance(tool_call, dict):
        return True
    google_extras = (tool_call.get("extra_content") or {}).get("google") or {}
    return bool(google_extras.get("thought_signature"))


def fill_in_provider_gaps(reply: ChatBody, model: ModelConfig) -> ChatBody:
    reply["model"] = model.id
    groq_extras = reply.get("x_groq")
    if not reply.get("usage") and isinstance(groq_extras, dict) and groq_extras.get("usage"):
        reply["usage"] = groq_extras["usage"]
    # Gemini can leave out the index of streamed tool calls; clients need it to join the pieces.
    for choice in reply.get("choices") or []:
        for position, tool_call in enumerate((choice.get("delta") or {}).get("tool_calls") or []):
            tool_call.setdefault("index", position)
    return reply


class OpenAICompatibleProvider:
    # Any provider that speaks OpenAI's chat format (OpenAI, Groq, Gemini) = one config entry.
    def __init__(
        self,
        config: ProviderConfig,
        connect_timeout_s: float,
        max_connections: int,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.name = config.name
        self._unsupported_params = frozenset(config.unsupported_params)
        self._json_format_with_tools = config.json_format_with_tools
        self._model_failure_codes = frozenset(config.model_failure_codes)
        self._thought_signature_placeholder = config.thought_signature_placeholder
        self._param_values = config.param_values
        self._connect_timeout_s = connect_timeout_s
        self._http_client = httpx.AsyncClient(
            base_url=config.base_url.rstrip("/") + "/",
            headers={"Authorization": f"Bearer {config.api_key}"},
            limits=httpx.Limits(max_connections=max_connections, max_keepalive_connections=max_connections),
            transport=transport,
        )

    async def complete(self, chat_body: ChatBody, model: ModelConfig, timeout_s: float) -> ChatBody:
        provider_body = self._provider_body(chat_body, model, stream=False)
        try:
            response = await self._http_client.post(
                "chat/completions",
                content=orjson.dumps(provider_body),
                headers=JSON_HEADERS,
                timeout=self._timeout(timeout_s),
            )
        except httpx.TimeoutException as error:
            raise ProviderError(self.name, "timed out") from error
        except httpx.TransportError as error:
            raise ProviderError(self.name, f"connection failed: {type(error).__name__}") from error
        if response.is_error:
            raise self._error_from_reply(response.status_code, response.content, response.headers)
        try:
            completion: ChatBody = orjson.loads(response.content)
        except orjson.JSONDecodeError as error:
            raise ProviderError(self.name, "reply is not valid JSON") from error
        return fill_in_provider_gaps(completion, model)

    async def stream(self, chat_body: ChatBody, model: ModelConfig, timeout_s: float) -> ChunkStream:
        provider_body = self._provider_body(chat_body, model, stream=True)
        try:
            async with self._http_client.stream(
                "POST",
                "chat/completions",
                content=orjson.dumps(provider_body),
                headers=JSON_HEADERS,
                timeout=self._timeout(timeout_s),
            ) as response:
                if response.is_error:
                    raise self._error_from_reply(response.status_code, await response.aread(), response.headers)
                async for event_data in read_sse_data(response.aiter_lines()):
                    if event_data == "[DONE]":
                        return
                    yield fill_in_provider_gaps(self._parse_chunk(event_data), model)
        except httpx.TimeoutException as error:
            raise ProviderError(self.name, "timed out") from error
        except httpx.TransportError as error:
            raise ProviderError(self.name, f"connection failed: {type(error).__name__}") from error

    async def close(self) -> None:
        await self._http_client.aclose()

    def _provider_body(self, chat_body: ChatBody, model: ModelConfig, *, stream: bool) -> ChatBody:
        provider_body = {name: value for name, value in chat_body.items() if name not in self._unsupported_params}
        for name, provider_values in self._param_values.items():
            value = provider_body.get(name)
            if isinstance(value, str) and value in provider_values:
                provider_body[name] = provider_values[value]
        if not self._json_format_with_tools and provider_body.get("tools"):
            # The format is still enforced: the gateway checks the final answer and repairs it once.
            provider_body.pop("response_format", None)
        if self._thought_signature_placeholder and isinstance(provider_body.get("messages"), list):
            provider_body["messages"] = with_thought_signatures(
                provider_body["messages"], self._thought_signature_placeholder
            )
        provider_body["model"] = model.upstream_model_id
        provider_body["stream"] = stream
        if stream:
            # Always ask for token usage: budgets and traces need the real counts.
            provider_body["stream_options"] = {**(chat_body.get("stream_options") or {}), "include_usage": True}
        return provider_body

    def _timeout(self, timeout_s: float) -> httpx.Timeout:
        return httpx.Timeout(timeout_s, connect=min(self._connect_timeout_s, timeout_s))

    def _parse_chunk(self, event_data: str) -> ChatBody:
        try:
            chunk = orjson.loads(event_data)
        except orjson.JSONDecodeError as error:
            raise ProviderError(self.name, "stream chunk is not valid JSON") from error
        if not isinstance(chunk, dict):
            raise ProviderError(self.name, "stream chunk is not a JSON object")
        if chunk.get("error"):
            raise ProviderError(self.name, provider_error_message(event_data.encode()))
        return chunk

    def _error_from_reply(self, status_code: int, raw_body: bytes, headers: httpx.Headers) -> ProviderError:
        return ProviderError(
            self.name,
            provider_error_message(raw_body),
            status_code,
            retry_after_seconds(headers),
            model_failed=provider_error_code(raw_body) in self._model_failure_codes,
        )

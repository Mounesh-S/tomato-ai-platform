import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from gateway.errors import GatewayError, invalid_request, json_response
from gateway.gateway_state import GatewayState, get_gateway_state
from gateway.providers.base import ProviderError
from gateway.sse import relay_as_sse

router = APIRouter()


class ChatCompletionRequest(BaseModel):
    # Fields we don't read (temperature, tools, ...) pass through to the provider untouched.
    model_config = ConfigDict(extra="allow")

    model: str = Field(min_length=1)
    messages: list[dict[str, Any]] = Field(min_length=1)
    stream: bool = False
    stream_options: dict[str, Any] | None = None


def parse_chat_request(raw_body: bytes) -> ChatCompletionRequest:
    try:
        return ChatCompletionRequest.model_validate_json(raw_body)
    except ValidationError as error:
        first_error = error.errors()[0]
        field_path = ".".join(str(part) for part in first_error["loc"]) or "body"
        raise invalid_request(f"{field_path}: {first_error['msg']}") from error


@router.post("/v1/chat/completions")
async def create_chat_completion(
    request: Request,
    gateway: Annotated[GatewayState, Depends(get_gateway_state)],
    authorization: Annotated[str | None, Header()] = None,
    x_tomato_route: Annotated[str | None, Header()] = None,
) -> Response:
    team = await gateway.team_lookup.find_team_by_api_key(authorization)
    chat_request = parse_chat_request(await request.body())
    route = team.route_named(x_tomato_route)
    model = gateway.model_selector.choose_model(chat_request.model, route)
    adapter = gateway.provider_adapters[model.provider]
    chat_body = chat_request.model_dump(exclude_unset=True)
    response_headers = {
        "X-Tomato-Request-Id": uuid.uuid4().hex,
        "X-Tomato-Provider": model.provider,
        "X-Tomato-Model": model.id,
    }

    if not chat_request.stream:
        try:
            completion = await adapter.complete(chat_body, model, route.timeout_s)
        except ProviderError as error:
            raise provider_failed(error) from error
        return json_response(completion, headers=response_headers)

    chunk_stream = adapter.stream(chat_body, model, route.timeout_s)
    # Wait for the first chunk before sending headers, so an early failure is still a normal HTTP error.
    try:
        first_chunk = await anext(chunk_stream)
    except ProviderError as error:
        await chunk_stream.aclose()
        raise provider_failed(error) from error
    except StopAsyncIteration as error:
        raise GatewayError(502, "provider_error", f"{model.provider}: empty stream") from error
    client_wants_usage = bool((chat_body.get("stream_options") or {}).get("include_usage"))
    return StreamingResponse(
        relay_as_sse(first_chunk, chunk_stream, client_wants_usage),
        media_type="text/event-stream",
        headers={**response_headers, "Cache-Control": "no-cache"},
    )


def provider_failed(error: ProviderError) -> GatewayError:
    return GatewayError(502, "provider_error", f"{error.provider_name}: {error}")

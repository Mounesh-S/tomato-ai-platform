import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from gateway.errors import invalid_request, json_response
from gateway.gateway_state import GatewayState, get_gateway_state
from gateway.limits.token_usage import answer_characters_in_completion, usage_or_estimate
from gateway.limits.usage_limiter import Reservation
from gateway.routing.chaos import parse_chaos_header
from gateway.routing.fallback_executor import ExecutionReport
from gateway.sse import relay_as_sse

router = APIRouter()


class ChatCompletionRequest(BaseModel):
    # Fields we don't read (temperature, tools, ...) pass through to the provider untouched.
    model_config = ConfigDict(extra="allow")

    model: str = Field(min_length=1)
    messages: list[dict[str, Any]] = Field(min_length=1)
    stream: bool = False
    stream_options: dict[str, Any] | None = None
    max_tokens: int | None = Field(default=None, gt=0)
    max_completion_tokens: int | None = Field(default=None, gt=0)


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
    x_tomato_chaos: Annotated[str | None, Header()] = None,
) -> Response:
    team = await gateway.team_lookup.find_team_by_api_key(authorization)
    chat_request = parse_chat_request(await request.body())
    route = team.route_named(x_tomato_route)
    planned_models = gateway.route_planner.plan_models(chat_request.model, route, stream=chat_request.stream)
    chaos_providers = parse_chaos_header(x_tomato_chaos) if gateway.chaos_header_enabled else frozenset()
    chat_body = chat_request.model_dump(exclude_unset=True)
    request_id = uuid.uuid4().hex
    accounting = gateway.usage_accounting
    reservation = await accounting.reserve(request_id, team, chat_body, planned_models)
    executor = gateway.fallback_executor

    if not chat_request.stream:
        try:
            completion, report = await executor.complete(chat_body, planned_models, route, chaos_providers)
        except BaseException:
            accounting.release(reservation)
            raise
        token_usage = usage_or_estimate(completion.get("usage"), chat_body, answer_characters_in_completion(completion))
        accounting.settle(reservation, report.answering_model, token_usage)
        return json_response(completion, headers=tomato_headers(request_id, report, reservation))

    # The first chunk arrives before headers are sent, so an early failure is still a normal HTTP error.
    try:
        (first_chunk, chunk_stream), report = await executor.start_stream(
            chat_body, planned_models, route, chaos_providers
        )
    except BaseException:
        accounting.release(reservation)
        raise

    def settle_stream(provider_usage: object, answer_characters: int) -> None:
        accounting.settle(
            reservation, report.answering_model, usage_or_estimate(provider_usage, chat_body, answer_characters)
        )

    client_wants_usage = bool((chat_request.stream_options or {}).get("include_usage"))
    return StreamingResponse(
        relay_as_sse(first_chunk, chunk_stream, client_wants_usage, settle_stream),
        media_type="text/event-stream",
        headers={**tomato_headers(request_id, report, reservation), "Cache-Control": "no-cache"},
    )


def tomato_headers(request_id: str, report: ExecutionReport, reservation: Reservation) -> dict[str, str]:
    final_model = report.final_model
    return {
        "X-Tomato-Request-Id": request_id,
        "X-Tomato-Provider": final_model.provider if final_model else "",
        "X-Tomato-Model": final_model.id if final_model else "",
        "X-Tomato-Fallback": str(report.used_fallback).lower(),
        "X-Tomato-Attempts": str(len(report.attempts)),
        "X-RateLimit-Limit-Requests": str(reservation.team.rpm),
        "X-RateLimit-Remaining-Requests": str(reservation.remaining_requests),
    }

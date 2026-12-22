import asyncio
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from gateway.errors import GatewayError, invalid_request, json_response
from gateway.gateway_state import GatewayState, get_gateway_state
from gateway.limits.token_usage import answer_characters_in_completion, usage_or_estimate
from gateway.limits.usage_limiter import Reservation
from gateway.routing.chaos import parse_chaos_header
from gateway.routing.fallback_executor import ExecutionReport
from gateway.sse import StreamOutcome, StreamSummary, relay_as_sse
from gateway.team_lookup import TeamContext
from gateway.tracing.request_trace import RequestTrace
from tomato_common.traces import TraceStatus

router = APIRouter()

# nginx's code for "client closed the connection", the usual choice in access logs.
CLIENT_CLOSED_REQUEST = 499
STREAM_OUTCOME_TRACE_STATUS = {
    StreamOutcome.COMPLETED: (TraceStatus.OK, 200),
    StreamOutcome.PROVIDER_ERROR: (TraceStatus.ERROR, 200),
    StreamOutcome.CLIENT_GONE: (TraceStatus.CANCELLED, CLIENT_CLOSED_REQUEST),
}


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
    x_tomato_session: Annotated[str | None, Header()] = None,
) -> Response:
    # Requests without a valid key are not traced, so key-guessing bots can't fill the trace table.
    team = await gateway.team_lookup.find_team_by_api_key(authorization)
    trace = RequestTrace(uuid.uuid4().hex, team, x_tomato_session)
    publish_trace = gateway.trace_publisher.publish
    try:
        return await serve_chat_completion(request, gateway, team, trace, x_tomato_route, x_tomato_chaos)
    except GatewayError as error:
        error.headers["X-Tomato-Request-Id"] = trace.request_id
        publish_trace(trace.finish(TraceStatus.ERROR, error.status_code, error.error_type, error.message))
        raise
    except asyncio.CancelledError:
        publish_trace(trace.finish(TraceStatus.CANCELLED, CLIENT_CLOSED_REQUEST))
        raise
    except Exception as error:
        publish_trace(trace.finish(TraceStatus.ERROR, 500, "internal_error", type(error).__name__))
        raise


async def serve_chat_completion(
    request: Request,
    gateway: GatewayState,
    team: TeamContext,
    trace: RequestTrace,
    x_tomato_route: str | None,
    x_tomato_chaos: str | None,
) -> Response:
    chat_request = parse_chat_request(await request.body())
    route = team.route_named(x_tomato_route)
    trace.describe_request(chat_request.model, chat_request.stream, route)
    planned_models = gateway.route_planner.plan_models(chat_request.model, route, stream=chat_request.stream)
    chaos_providers = parse_chaos_header(x_tomato_chaos) if gateway.chaos_header_enabled else frozenset()
    chat_body = chat_request.model_dump(exclude_unset=True)
    accounting = gateway.usage_accounting
    reservation = await accounting.reserve(trace.request_id, team, chat_body, planned_models)
    executor = gateway.fallback_executor
    report = trace.execution_report

    if not chat_request.stream:
        try:
            completion = await executor.complete(chat_body, planned_models, route, chaos_providers, report)
        except BaseException:
            accounting.release(reservation)
            raise
        trace.mark_response_started()
        token_usage = usage_or_estimate(completion.get("usage"), chat_body, answer_characters_in_completion(completion))
        trace.record_usage(token_usage, accounting.settle(reservation, report.answering_model, token_usage))
        gateway.trace_publisher.publish(trace.finish(TraceStatus.OK, 200))
        return json_response(completion, headers=tomato_headers(trace.request_id, report, reservation))

    # The first chunk arrives before headers are sent, so an early failure is still a normal HTTP error.
    try:
        first_chunk, chunk_stream = await executor.start_stream(
            chat_body, planned_models, route, chaos_providers, report
        )
    except BaseException:
        accounting.release(reservation)
        raise
    trace.mark_response_started()

    def finish_stream(stream_summary: StreamSummary) -> None:
        token_usage = usage_or_estimate(stream_summary.provider_usage, chat_body, stream_summary.answer_characters)
        trace.record_usage(token_usage, accounting.settle(reservation, report.answering_model, token_usage))
        trace_status, http_status = STREAM_OUTCOME_TRACE_STATUS[stream_summary.outcome]
        error_type = None if trace_status is TraceStatus.OK else stream_summary.outcome.value
        gateway.trace_publisher.publish(
            trace.finish(trace_status, http_status, error_type, stream_summary.error_message)
        )

    client_wants_usage = bool((chat_request.stream_options or {}).get("include_usage"))
    return StreamingResponse(
        relay_as_sse(first_chunk, chunk_stream, client_wants_usage, finish_stream),
        media_type="text/event-stream",
        headers={**tomato_headers(trace.request_id, report, reservation), "Cache-Control": "no-cache"},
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

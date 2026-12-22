import asyncio
from dataclasses import dataclass

from fastapi import Response
from fastapi.responses import StreamingResponse

from gateway.chat_request import parse_chat_request
from gateway.errors import GatewayError, json_response
from gateway.gateway_state import GatewayState
from gateway.guardrails.blocked_topics import reject_blocked_topics
from gateway.guardrails.pii_redaction import PiiRedaction
from gateway.guardrails.response_format import AnswerCheck, answer_check_for, answer_errors
from gateway.limits.token_usage import answer_characters_in_completion, usage_or_estimate
from gateway.limits.usage_limiter import Reservation
from gateway.providers.base import ChatBody
from gateway.routing.chaos import parse_chaos_header
from gateway.routing.fallback_executor import ExecutionReport
from gateway.sse import StreamOutcome, StreamSummary, completion_as_chunks, relay_as_sse, replay_as_sse
from gateway.team_lookup import RoutePolicy, TeamContext
from gateway.tracing.request_trace import RequestTrace
from tomato_common.provider_catalog import ModelConfig
from tomato_common.traces import TraceStatus

# Bodies bigger than this are scanned for personal data off the event loop, so other requests don't wait.
REDACT_IN_THREAD_BYTES = 32_768
# nginx's code for "client closed the connection", the usual choice in access logs.
CLIENT_CLOSED_REQUEST = 499
STREAM_OUTCOME_TRACE_STATUS = {
    StreamOutcome.COMPLETED: (TraceStatus.OK, 200),
    StreamOutcome.PROVIDER_ERROR: (TraceStatus.ERROR, 200),
    StreamOutcome.CLIENT_GONE: (TraceStatus.CANCELLED, CLIENT_CLOSED_REQUEST),
}
REPAIR_INSTRUCTION = (
    "Your previous reply did not match the required JSON format. Problems: {errors}. "
    "Reply again with only the corrected JSON."
)


@dataclass(frozen=True, slots=True)
class PreparedChat:
    chat_body: ChatBody
    route: RoutePolicy
    planned_models: list[ModelConfig]
    chaos_providers: frozenset[str]
    redaction: PiiRedaction
    answer_check: AnswerCheck | None
    stream_to_client: bool
    client_wants_usage: bool


class ChatCompletionFlow:
    # Takes one chat request through guardrails, budgets and providers and back, noting each step in its trace.
    def __init__(self, gateway: GatewayState, team: TeamContext, trace: RequestTrace) -> None:
        self._gateway = gateway
        self._team = team
        self._trace = trace

    async def run(self, raw_body: bytes, route_name: str | None, chaos_header: str | None) -> Response:
        prepared = await self._prepare(raw_body, route_name, chaos_header)
        accounting = self._gateway.usage_accounting
        reservation = await accounting.reserve(
            self._trace.request_id, self._team, prepared.chat_body, prepared.planned_models
        )
        try:
            if prepared.stream_to_client and prepared.answer_check is None:
                return await self._stream_answer(prepared, reservation)
            completion, errors = await self._checked_answer(prepared, reservation)
        except BaseException:
            # Settling twice is harmless: the reservation is gone after the first time.
            accounting.release(reservation)
            raise
        self._trace.mark_response_started()
        if errors:
            raise GatewayError(
                422,
                "json_schema_validation_failed",
                "The answer did not match the requested format, even after one repair try: " + "; ".join(errors),
            )
        self._gateway.trace_publisher.publish(self._trace.finish(TraceStatus.OK, 200))
        headers = tomato_headers(self._trace.request_id, self._trace.execution_report, reservation)
        if prepared.stream_to_client:
            # A checked stream had to wait for the whole answer, so it is replayed as one stream now.
            replayed_chunks = completion_as_chunks(completion, prepared.client_wants_usage)
            return StreamingResponse(
                replay_as_sse(replayed_chunks),
                media_type="text/event-stream",
                headers={**headers, "Cache-Control": "no-cache"},
            )
        return json_response(completion, headers=headers)

    async def _prepare(self, raw_body: bytes, route_name: str | None, chaos_header: str | None) -> PreparedChat:
        chat_request = parse_chat_request(raw_body)
        route = self._team.route_named(route_name)
        self._trace.describe_request(chat_request.model, chat_request.stream, route)
        reject_blocked_topics(self._team.blocked_topics, chat_request.messages)
        chat_body = chat_request.model_dump(exclude_unset=True)
        answer_check = answer_check_for(chat_body.get("response_format"))
        redaction = PiiRedaction()
        if len(raw_body) > REDACT_IN_THREAD_BYTES:
            chat_body["messages"] = await asyncio.to_thread(redaction.redact_messages, chat_request.messages)
        else:
            chat_body["messages"] = redaction.redact_messages(chat_request.messages)
        self._trace.record_pii_redacted(redaction.redacted_count)
        streams_from_provider = chat_request.stream and answer_check is None
        if not streams_from_provider:
            chat_body.pop("stream", None)
            chat_body.pop("stream_options", None)
        gateway = self._gateway
        return PreparedChat(
            chat_body=chat_body,
            route=route,
            planned_models=gateway.route_planner.plan_models(chat_request.model, route, stream=streams_from_provider),
            chaos_providers=parse_chaos_header(chaos_header) if gateway.chaos_header_enabled else frozenset(),
            redaction=redaction,
            answer_check=answer_check,
            stream_to_client=chat_request.stream,
            client_wants_usage=bool((chat_request.stream_options or {}).get("include_usage")),
        )

    async def _checked_answer(self, prepared: PreparedChat, reservation: Reservation) -> tuple[ChatBody, list[str]]:
        # Returns the answer and, if it still breaks the requested format after one repair try, what is wrong.
        completion = await self._answer_once(prepared.chat_body, prepared.planned_models, prepared, reservation)
        if prepared.answer_check is None:
            return completion, []
        failing_answer, errors = answer_errors(prepared.answer_check, completion)
        if failing_answer is None:
            return completion, []
        self._trace.mark_json_repair_used()
        redaction = prepared.redaction
        repair_body = {
            **prepared.chat_body,
            "messages": [
                *prepared.chat_body["messages"],
                {"role": "assistant", "content": redaction.redact_text(failing_answer)},
                {"role": "user", "content": redaction.redact_text(REPAIR_INSTRUCTION.format(errors="; ".join(errors)))},
            ],
        }
        # The model that answered gets to fix its own answer first.
        answering_model = self._trace.execution_report.answering_model
        repair_models = [answering_model, *(model for model in prepared.planned_models if model != answering_model)]
        repaired_completion = await self._answer_once(repair_body, repair_models, prepared, reservation)
        return repaired_completion, answer_errors(prepared.answer_check, repaired_completion)[1]

    async def _answer_once(
        self, chat_body: ChatBody, models: list[ModelConfig], prepared: PreparedChat, reservation: Reservation
    ) -> ChatBody:
        report = self._trace.execution_report
        completion = await self._gateway.fallback_executor.complete(
            chat_body, models, prepared.route, prepared.chaos_providers, report
        )
        token_usage = usage_or_estimate(completion.get("usage"), chat_body, answer_characters_in_completion(completion))
        cost_micro_inr = self._gateway.usage_accounting.settle(reservation, report.answering_model, token_usage)
        self._trace.add_usage(token_usage, cost_micro_inr)
        prepared.redaction.restore_completion(completion)
        return completion

    async def _stream_answer(self, prepared: PreparedChat, reservation: Reservation) -> Response:
        # The first chunk arrives before headers are sent, so an early failure is still a normal HTTP error.
        report = self._trace.execution_report
        first_chunk, chunk_stream = await self._gateway.fallback_executor.start_stream(
            prepared.chat_body, prepared.planned_models, prepared.route, prepared.chaos_providers, report
        )
        self._trace.mark_response_started()
        accounting, trace, publish_trace = self._gateway.usage_accounting, self._trace, self._gateway.trace_publisher

        def finish_stream(stream_summary: StreamSummary) -> None:
            token_usage = usage_or_estimate(
                stream_summary.provider_usage, prepared.chat_body, stream_summary.answer_characters
            )
            trace.add_usage(token_usage, accounting.settle(reservation, report.answering_model, token_usage))
            trace_status, http_status = STREAM_OUTCOME_TRACE_STATUS[stream_summary.outcome]
            error_type = None if trace_status is TraceStatus.OK else stream_summary.outcome.value
            publish_trace.publish(trace.finish(trace_status, http_status, error_type, stream_summary.error_message))

        return StreamingResponse(
            relay_as_sse(
                first_chunk,
                chunk_stream,
                prepared.client_wants_usage,
                finish_stream,
                prepared.redaction.stream_restorer(),
            ),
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

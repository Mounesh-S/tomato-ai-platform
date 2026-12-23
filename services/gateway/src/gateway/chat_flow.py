import asyncio
import time
from dataclasses import dataclass

from fastapi import Response
from fastapi.responses import StreamingResponse

from gateway.caching.cache_key import CacheKey, cache_key_for, is_cacheable
from gateway.caching.response_cache import CacheLookup
from gateway.chat_request import ChatCompletionRequest, parse_chat_request
from gateway.errors import GatewayError, invalid_request, json_response
from gateway.gateway_state import GatewayState
from gateway.guardrails.blocked_topics import reject_blocked_topics
from gateway.guardrails.pii_redaction import PiiRedaction, pseudonymous_user
from gateway.guardrails.response_format import AnswerCheck, answer_check_for, answer_errors
from gateway.limits.token_usage import answer_characters_in_completion, usage_or_estimate
from gateway.limits.usage_limiter import Reservation
from gateway.prompts.prompt_template import render_messages
from gateway.providers.base import ChatBody
from gateway.routing.chaos import parse_chaos_header
from gateway.routing.fallback_executor import ExecutionReport
from gateway.routing.shadow_runner import MainAnswer, answer_text_in, tool_names_in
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
AUTO_MODEL = "auto"
# Sent as X-Tomato-Cache: bypass, e.g. by the eval runner, which must measure real model answers.
CACHE_BYPASS = "bypass"
REPAIR_INSTRUCTION = (
    "Your previous reply did not match the required JSON format. Problems: {errors}. "
    "Reply again with only the corrected JSON."
)


@dataclass(frozen=True, slots=True)
class TomatoOptions:
    # The gateway's own request headers.
    route_name: str | None = None
    session_id: str | None = None
    chaos: str | None = None
    cache: str | None = None
    prompt: str | None = None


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
    cache_key: CacheKey | None


class ChatCompletionFlow:
    # Takes one chat request through guardrails, budgets and providers and back, noting each step in its trace.
    def __init__(self, gateway: GatewayState, team: TeamContext, trace: RequestTrace) -> None:
        self._gateway = gateway
        self._team = team
        self._trace = trace

    async def run(self, raw_body: bytes, options: TomatoOptions) -> Response:
        prepared = await self._prepare(raw_body, options)
        accounting = self._gateway.usage_accounting
        # Limits come before the cache, so a team over its budget is refused even for a saved answer.
        reservation = await accounting.reserve(
            self._trace.request_id, self._team, prepared.chat_body, prepared.planned_models
        )
        cache_lookup = None
        try:
            if prepared.cache_key is not None:
                cache_lookup = await self._gateway.response_cache.lookup(self._team.team_id, prepared.cache_key)
                cached_answer = cache_lookup.answer
                self._trace.record_cache_result(
                    cache_lookup.result, cached_answer.get("model") if cached_answer else None
                )
                if cached_answer is not None:
                    accounting.release(reservation)
                    return self._cached_response(prepared, cached_answer, cache_lookup, reservation)
            if prepared.stream_to_client and prepared.answer_check is None:
                return await self._stream_answer(prepared, reservation, cache_lookup)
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
        if prepared.cache_key is not None and cache_lookup is not None:
            # Saved before replying, so a repeat sent the moment this answer arrives finds it.
            await self._gateway.response_cache.save(self._team.team_id, prepared.cache_key, cache_lookup, completion)
        self._gateway.trace_publisher.publish(self._trace.finish(TraceStatus.OK, 200))
        self._shadow(prepared, answer_text_in(completion), tool_names_in(completion))
        headers = answer_headers(self._trace, reservation, cache_lookup)
        return answer_response(completion, prepared, headers)

    def _cached_response(
        self, prepared: PreparedChat, cached_answer: ChatBody, cache_lookup: CacheLookup, reservation: Reservation
    ) -> Response:
        self._trace.mark_response_started()
        self._gateway.trace_publisher.publish(self._trace.finish(TraceStatus.OK, 200))
        answer = {**cached_answer, "id": f"chatcmpl-{self._trace.request_id}", "created": int(time.time())}
        headers = answer_headers(self._trace, reservation, cache_lookup)
        return answer_response(answer, prepared, headers)

    async def _prepare(self, raw_body: bytes, options: TomatoOptions) -> PreparedChat:
        chat_request = parse_chat_request(raw_body)
        # Who the request is for, so one person stays on one side of an A/B test.
        subject = chat_request.user or options.session_id or str(self._team.api_key_id)
        route, experiment_arm = self._team.choose_route(options.route_name, subject)
        self._trace.describe_request(chat_request.model, chat_request.stream, route, experiment_arm)
        chat_body = await self._body_with_prompt(chat_request, options.prompt)
        reject_blocked_topics(self._team.blocked_topics, chat_body["messages"])
        answer_check = answer_check_for(chat_body.get("response_format"))
        redaction = PiiRedaction()
        if len(raw_body) > REDACT_IN_THREAD_BYTES:
            chat_body["messages"] = await asyncio.to_thread(redaction.redact_messages, chat_body["messages"])
        else:
            chat_body["messages"] = redaction.redact_messages(chat_body["messages"])
        self._trace.record_pii_redacted(redaction.redacted_count)
        if chat_request.user:
            chat_body["user"] = pseudonymous_user(self._team.team_id, chat_request.user)
        # Free-form caller notes that no provider needs and that may hold anything.
        chat_body.pop("metadata", None)
        streams_from_provider = chat_request.stream and answer_check is None
        if not streams_from_provider:
            chat_body.pop("stream", None)
            chat_body.pop("stream_options", None)
        gateway = self._gateway
        chaos_providers = parse_chaos_header(options.chaos) if gateway.chaos_header_enabled else frozenset()
        # Personal data and chaos tests are never cached: one must not be stored, the other must reach providers.
        use_cache = (
            route.cache_enabled
            and options.cache != CACHE_BYPASS
            and redaction.redacted_count == 0
            and not chaos_providers
            and is_cacheable(chat_body, gateway.cache_max_temperature)
        )
        return PreparedChat(
            chat_body=chat_body,
            route=route,
            planned_models=gateway.route_planner.plan_models(chat_body["model"], route, stream=streams_from_provider),
            chaos_providers=chaos_providers,
            redaction=redaction,
            answer_check=answer_check,
            stream_to_client=chat_request.stream,
            client_wants_usage=bool((chat_request.stream_options or {}).get("include_usage")),
            cache_key=cache_key_for(chat_body, route, chat_body["model"]) if use_cache else None,
        )

    async def _body_with_prompt(self, chat_request: ChatCompletionRequest, prompt_reference: str | None) -> ChatBody:
        chat_body = chat_request.model_dump(exclude_unset=True)
        prompt_variables = chat_body.pop("prompt_variables", None) or {}
        if prompt_reference:
            prompt = await self._gateway.prompt_registry.find(self._team.team_id, prompt_reference)
            self._trace.record_prompt(prompt.name, prompt.version)
            # The prompt's settings are defaults: anything the request sets itself wins.
            chat_body = {**prompt.params, **chat_body}
            prompt_messages = render_messages(prompt.name, prompt.messages, prompt_variables)
            chat_body["messages"] = [*prompt_messages, *chat_body.get("messages", [])]
            if prompt.model and chat_body["model"] == AUTO_MODEL:
                chat_body["model"] = prompt.model
        if not chat_body.get("messages"):
            raise invalid_request("messages: at least one message is needed, or a prompt named in X-Tomato-Prompt")
        return chat_body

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

    def _shadow(self, prepared: PreparedChat, answer_text: str | None, tool_names: frozenset[str] | None) -> None:
        # Compared as the model saw it: the caller's copy has real values where the shadow has placeholders.
        main_answer = MainAnswer(
            request_id=self._trace.request_id,
            model_id=self._trace.execution_report.answering_model.id,
            text=prepared.redaction.redact_text(answer_text) if answer_text else None,
            tool_names=tool_names,
        )
        self._gateway.shadow_runner.maybe_shadow(
            self._team.team_id, self._team.shadow_test, prepared.chat_body, main_answer, prepared.answer_check
        )

    async def _stream_answer(
        self, prepared: PreparedChat, reservation: Reservation, cache_lookup: CacheLookup | None
    ) -> Response:
        # The first chunk arrives before headers are sent, so an early failure is still a normal HTTP error.
        report = self._trace.execution_report
        first_chunk, chunk_stream = await self._gateway.fallback_executor.start_stream(
            prepared.chat_body, prepared.planned_models, prepared.route, prepared.chaos_providers, report
        )
        self._trace.mark_response_started()
        accounting, trace, publish_trace = self._gateway.usage_accounting, self._trace, self._gateway.trace_publisher

        def save_streamed_answer(stream_summary: StreamSummary, first_chunk: ChatBody) -> None:
            # A stream ends inside the response, so its answer is saved in the background.
            if prepared.cache_key is not None and cache_lookup is not None:
                self._gateway.response_cache.save_in_background(
                    self._team.team_id,
                    prepared.cache_key,
                    cache_lookup,
                    streamed_answer(stream_summary, report, first_chunk),
                )

        def finish_stream(stream_summary: StreamSummary) -> None:
            token_usage = usage_or_estimate(
                stream_summary.provider_usage, prepared.chat_body, stream_summary.answer_characters
            )
            trace.add_usage(token_usage, accounting.settle(reservation, report.answering_model, token_usage))
            if stream_summary.outcome is StreamOutcome.COMPLETED and stream_summary.answer_text:
                save_streamed_answer(stream_summary, first_chunk)
            if stream_summary.outcome is StreamOutcome.COMPLETED:
                self._shadow(prepared, stream_summary.answer_text, None)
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
            headers={
                **tomato_headers(trace, reservation, cache_lookup),
                "Cache-Control": "no-cache",
            },
        )


def answer_response(answer: ChatBody, prepared: PreparedChat, headers: dict[str, str]) -> Response:
    if prepared.stream_to_client:
        # The answer is already whole (checked, or from the cache), so it is replayed as one stream.
        replayed_chunks = completion_as_chunks(answer, prepared.client_wants_usage)
        return StreamingResponse(
            replay_as_sse(replayed_chunks),
            media_type="text/event-stream",
            headers={**headers, "Cache-Control": "no-cache"},
        )
    return json_response(answer, headers=headers)


def streamed_answer(stream_summary: StreamSummary, report: ExecutionReport, first_chunk: ChatBody) -> ChatBody:
    return {
        "id": first_chunk.get("id"),
        "object": "chat.completion",
        "created": first_chunk.get("created"),
        "model": report.answering_model.id,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": stream_summary.answer_text},
                "finish_reason": stream_summary.finish_reason,
            }
        ],
        "usage": stream_summary.provider_usage,
    }


def answer_headers(trace: RequestTrace, reservation: Reservation, cache_lookup: CacheLookup | None) -> dict[str, str]:
    # A whole answer's cost is known before it is sent; a stream's is only known at its end.
    return {
        **tomato_headers(trace, reservation, cache_lookup),
        "X-Tomato-Cost-Micro-Inr": str(trace.cost_micro_inr),
    }


def tomato_headers(trace: RequestTrace, reservation: Reservation, cache_lookup: CacheLookup | None) -> dict[str, str]:
    report = trace.execution_report
    final_model = report.final_model
    cache_headers = {"X-Tomato-Cache": cache_lookup.result.value} if cache_lookup else {}
    arm_headers = {"X-Tomato-Experiment-Arm": trace.experiment_arm.value} if trace.experiment_arm else {}
    return {
        **cache_headers,
        **arm_headers,
        "X-Tomato-Request-Id": trace.request_id,
        "X-Tomato-Route": trace.route_name or "",
        "X-Tomato-Provider": final_model.provider if final_model else "",
        "X-Tomato-Model": final_model.id if final_model else "",
        "X-Tomato-Fallback": str(report.used_fallback).lower(),
        "X-Tomato-Attempts": str(len(report.attempts)),
        "X-RateLimit-Limit-Requests": str(reservation.team.rpm),
        "X-RateLimit-Remaining-Requests": str(reservation.remaining_requests),
    }

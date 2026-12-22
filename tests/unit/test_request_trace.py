import dataclasses

import asyncpg

from gateway.limits.token_usage import TokenUsage
from gateway.routing.fallback_executor import Attempt, AttemptOutcome
from gateway.tracing.request_trace import RequestTrace
from tests.unit.helpers import make_model, make_route, make_team
from tomato_common.traces import TraceRecord, TraceStatus


def test_answered_request_records_model_attempts_usage_and_overhead() -> None:
    trace = RequestTrace("req-1", make_team(), session_id="chat-42")
    trace.describe_request("auto", stream=True, route=make_route())
    trace.execution_report.attempts += [
        Attempt("alpha", "alpha-small", AttemptOutcome.CHAOS),
        Attempt("beta", "beta", AttemptOutcome.SUCCEEDED, duration_ms=0.0),
    ]
    trace.execution_report.final_model = make_model("beta", "beta")
    trace.mark_response_started()
    trace.add_usage(TokenUsage(prompt_tokens=12, completion_tokens=30, estimated=False), cost_micro_inr=900)

    trace_record = trace.finish(TraceStatus.OK, 200)

    assert (trace_record.provider, trace_record.model_id) == ("beta", "beta")
    assert trace_record.used_fallback
    assert [attempt.outcome for attempt in trace_record.attempts] == ["chaos", "succeeded"]
    assert (trace_record.prompt_tokens, trace_record.completion_tokens, trace_record.cost_micro_inr) == (12, 30, 900)
    assert trace_record.session_id == "chat-42"
    assert trace_record.first_token_ms is not None
    assert trace_record.gateway_overhead_ms is not None


def test_rejected_request_is_still_a_full_record() -> None:
    trace = RequestTrace("req-2", make_team(), session_id=None)
    trace_record = trace.finish(TraceStatus.ERROR, 429, "rate_limit_exceeded", "x" * 1000)
    assert trace_record.model_id is None
    assert trace_record.gateway_overhead_ms is None
    assert trace_record.error_message is not None
    assert len(trace_record.error_message) == 300


def test_personal_data_in_error_text_is_hidden_in_the_trace() -> None:
    trace = RequestTrace("req-4", make_team(), session_id=None)
    trace_record = trace.finish(TraceStatus.ERROR, 422, "json_schema_validation_failed", "$.id: '9876543210' is bad")
    assert trace_record.error_message == "$.id: '[PHONE_1]' is bad"


def test_record_survives_the_trip_through_json() -> None:
    team = make_team()
    # Teams loaded from Postgres carry asyncpg's own UUID type, which plain orjson refuses.
    team = dataclasses.replace(team, team_id=asyncpg.pgproto.pgproto.UUID(str(team.team_id)))
    trace = RequestTrace("req-3", team, session_id=None)
    trace.execution_report.attempts.append(Attempt("alpha", "alpha-small", AttemptOutcome.FAILED, 12.5, 503, "down"))
    trace_record = trace.finish(TraceStatus.ERROR, 503, "all_providers_failed", "All providers failed")
    assert TraceRecord.from_json(trace_record.to_json()) == trace_record

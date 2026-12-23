import datetime
import time

from gateway.guardrails.pii_redaction import PiiRedaction
from gateway.limits.token_usage import TokenUsage
from gateway.routing.fallback_executor import ExecutionReport
from gateway.routing.route_experiment import ExperimentArm
from gateway.team_lookup import RoutePolicy, TeamContext
from tomato_common.traces import TraceAttempt, TraceRecord, TraceStatus

MAX_ERROR_LENGTH = 300
MAX_SESSION_ID_LENGTH = 128


def safe_error_text(error_message: str | None) -> str | None:
    # Error text can quote what the user or model wrote, so traces get it with personal data hidden.
    if not error_message:
        return None
    return PiiRedaction().redact_text(error_message)[:MAX_ERROR_LENGTH]


class RequestTrace:
    # Collects what happens to one request while it runs, then becomes one TraceRecord.
    def __init__(self, request_id: str, team: TeamContext, session_id: str | None) -> None:
        self.request_id = request_id
        self.execution_report = ExecutionReport()
        self._team = team
        self._session_id = session_id[:MAX_SESSION_ID_LENGTH] if session_id else None
        self._started_at = datetime.datetime.now(datetime.UTC)
        self._started_s = time.perf_counter()
        self._route: RoutePolicy | None = None
        self.experiment_arm: ExperimentArm | None = None
        self._requested_model: str | None = None
        self._stream = False
        self._response_started_ms: float | None = None
        self._token_usage: TokenUsage | None = None
        self._cost_micro_inr = 0
        self._pii_redacted_count = 0
        self._json_repair_used = False
        self._cache_result: str | None = None
        self._prompt_name: str | None = None
        self._prompt_version: int | None = None
        self._cached_model_id: str | None = None

    @property
    def cost_micro_inr(self) -> int:
        return self._cost_micro_inr

    @property
    def route_name(self) -> str | None:
        return self._route.name if self._route else None

    def describe_request(
        self, requested_model: str, stream: bool, route: RoutePolicy, experiment_arm: ExperimentArm | None = None
    ) -> None:
        self._requested_model = requested_model
        self._stream = stream
        self._route = route
        self.experiment_arm = experiment_arm

    def mark_response_started(self) -> None:
        self._response_started_ms = self._elapsed_ms()

    def add_usage(self, token_usage: TokenUsage, cost_micro_inr: int) -> None:
        self._token_usage = token_usage if self._token_usage is None else self._token_usage + token_usage
        self._cost_micro_inr += cost_micro_inr

    def record_pii_redacted(self, redacted_count: int) -> None:
        self._pii_redacted_count = redacted_count

    def mark_json_repair_used(self) -> None:
        self._json_repair_used = True

    def record_prompt(self, prompt_name: str, prompt_version: int) -> None:
        self._prompt_name = prompt_name
        self._prompt_version = prompt_version

    def record_cache_result(self, cache_result: str, cached_model_id: str | None = None) -> None:
        self._cache_result = cache_result
        self._cached_model_id = cached_model_id

    def finish(
        self,
        status: TraceStatus,
        http_status: int,
        error_type: str | None = None,
        error_message: str | None = None,
    ) -> TraceRecord:
        report = self.execution_report
        final_model = report.final_model
        token_usage = self._token_usage
        return TraceRecord(
            request_id=self.request_id,
            started_at=self._started_at,
            team_id=self._team.team_id,
            api_key_id=self._team.api_key_id,
            session_id=self._session_id,
            route_name=self._route.name if self._route else None,
            strategy=self._route.strategy if self._route else None,
            requested_model=self._requested_model,
            provider=final_model.provider if final_model else None,
            model_id=final_model.id if final_model else self._cached_model_id,
            stream=self._stream,
            status=status,
            http_status=http_status,
            error_type=error_type,
            error_message=safe_error_text(error_message),
            attempts=tuple(
                TraceAttempt(
                    provider=attempt.provider_name,
                    model_id=attempt.model_id,
                    outcome=attempt.outcome,
                    duration_ms=round(attempt.duration_ms, 1),
                    status_code=attempt.status_code,
                    error_message=safe_error_text(attempt.error_message),
                )
                for attempt in report.attempts
            ),
            used_fallback=report.used_fallback,
            prompt_tokens=token_usage.prompt_tokens if token_usage else 0,
            completion_tokens=token_usage.completion_tokens if token_usage else 0,
            usage_estimated=token_usage.estimated if token_usage else False,
            cost_micro_inr=self._cost_micro_inr,
            latency_ms=round(self._elapsed_ms(), 1),
            first_token_ms=round(self._response_started_ms, 1)
            if self._stream and self._response_started_ms is not None
            else None,
            gateway_overhead_ms=self._gateway_overhead_ms(),
            pii_redacted_count=self._pii_redacted_count,
            json_repair_used=self._json_repair_used,
            cache_result=self._cache_result,
            prompt_name=self._prompt_name,
            prompt_version=self._prompt_version,
            experiment_arm=self.experiment_arm.value if self.experiment_arm else None,
        )

    def _gateway_overhead_ms(self) -> float | None:
        # Time until the response started that was not spent waiting on a provider.
        if self._response_started_ms is None:
            return None
        provider_ms = sum(attempt.duration_ms for attempt in self.execution_report.attempts)
        return round(max(0.0, self._response_started_ms - provider_ms), 1)

    def _elapsed_ms(self) -> float:
        return (time.perf_counter() - self._started_s) * 1000

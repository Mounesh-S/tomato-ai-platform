import datetime
import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Self

import orjson

TRACE_STREAM = "traces"
TRACE_FIELD = b"record"


class TraceStatus(StrEnum):
    OK = "ok"
    ERROR = "error"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class TraceAttempt:
    provider: str
    model_id: str
    outcome: str
    duration_ms: float
    status_code: int | None
    error_message: str | None


@dataclass(frozen=True, slots=True)
class TraceRecord:
    # One request as the gateway saw it; the gateway writes it and the trace worker stores it.
    request_id: str
    started_at: datetime.datetime
    team_id: uuid.UUID
    api_key_id: uuid.UUID
    session_id: str | None
    route_name: str | None
    strategy: str | None
    requested_model: str | None
    provider: str | None
    model_id: str | None
    stream: bool
    status: TraceStatus
    http_status: int
    error_type: str | None
    error_message: str | None
    attempts: tuple[TraceAttempt, ...]
    used_fallback: bool
    prompt_tokens: int
    completion_tokens: int
    usage_estimated: bool
    cost_micro_inr: int
    latency_ms: float
    first_token_ms: float | None
    gateway_overhead_ms: float | None
    # Fields added later have defaults, so traces queued by an older gateway still load.
    pii_redacted_count: int = 0
    json_repair_used: bool = False
    cache_result: str | None = None
    prompt_name: str | None = None
    prompt_version: int | None = None
    experiment_arm: str | None = None

    def to_json(self) -> bytes:
        # default=str covers asyncpg's own UUID type, which orjson does not know.
        return orjson.dumps(self, default=str)

    @classmethod
    def from_json(cls, payload: bytes) -> Self:
        fields = orjson.loads(payload)
        fields["started_at"] = datetime.datetime.fromisoformat(fields["started_at"])
        fields["team_id"] = uuid.UUID(fields["team_id"])
        fields["api_key_id"] = uuid.UUID(fields["api_key_id"])
        fields["status"] = TraceStatus(fields["status"])
        fields["attempts"] = tuple(TraceAttempt(**attempt) for attempt in fields["attempts"])
        return cls(**fields)

from enum import StrEnum

SMOOTHING_FACTOR = 0.2
# Untried models rank in the middle, so they still get traffic and get measured.
UNMEASURED_LATENCY_S = 1.0


class LatencyKind(StrEnum):
    # Streams are judged by time to first chunk, normal calls by time to the full answer.
    FIRST_CHUNK = "first_chunk"
    FULL_ANSWER = "full_answer"


class LatencyTracker:
    # Moving average of recent latency per model, kept in memory for the "fastest" strategy.
    def __init__(self) -> None:
        self._average_latency_s: dict[tuple[LatencyKind, str], float] = {}

    def record_latency(self, kind: LatencyKind, model_id: str, latency_s: float) -> None:
        key = (kind, model_id)
        previous_average = self._average_latency_s.get(key)
        self._average_latency_s[key] = (
            latency_s
            if previous_average is None
            else previous_average + SMOOTHING_FACTOR * (latency_s - previous_average)
        )

    def estimated_latency_s(self, kind: LatencyKind, model_id: str) -> float:
        return self._average_latency_s.get((kind, model_id), UNMEASURED_LATENCY_S)

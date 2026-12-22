import re
from dataclasses import dataclass
from typing import Any, Protocol

import orjson

from eval_runner.gateway_client import GatewayClient

CODE_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")
JUDGE_SYSTEM_PROMPT = (
    "You grade answers. Compare the ANSWER with the EXPECTED answer for the given INPUT. "
    "Score 1 (wrong) to 5 (fully correct and complete). Judge meaning, not wording."
)
JUDGE_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "grade",
        "schema": {
            "type": "object",
            "properties": {"score": {"type": "integer", "minimum": 1, "maximum": 5}},
            "required": ["score"],
        },
    },
}


@dataclass(frozen=True, slots=True)
class Score:
    # 0 to 1, so every scorer reports on the same scale.
    value: float
    judge_cost_micro_inr: int = 0


class Scorer(Protocol):
    async def score(self, answer_text: str, expected: object, variables: dict[str, Any]) -> Score: ...


def normalized_text(text: str) -> str:
    return " ".join(text.casefold().split()).rstrip(".")


def same_value(answer_value: object, expected_value: object) -> bool:
    if isinstance(answer_value, str) and isinstance(expected_value, str):
        return normalized_text(answer_value) == normalized_text(expected_value)
    return answer_value == expected_value


class ExactScorer:
    async def score(self, answer_text: str, expected: object, variables: dict[str, Any]) -> Score:
        return Score(1.0 if normalized_text(answer_text) == normalized_text(str(expected)) else 0.0)


class JsonFieldsScorer:
    # The share of expected fields the answer got right; extra fields don't matter.
    async def score(self, answer_text: str, expected: object, variables: dict[str, Any]) -> Score:
        try:
            answer = orjson.loads(CODE_FENCE.sub("", answer_text.strip()))
        except orjson.JSONDecodeError:
            return Score(0.0)
        if not isinstance(answer, dict) or not isinstance(expected, dict) or not expected:
            return Score(0.0)
        matching_fields = sum(1 for field, value in expected.items() if same_value(answer.get(field), value))
        return Score(matching_fields / len(expected))


class LlmJudgeScorer:
    def __init__(self, gateway_client: GatewayClient, api_key: str, session_id: str, judge_model: str) -> None:
        self._gateway_client = gateway_client
        self._api_key = api_key
        self._session_id = session_id
        self._judge_model = judge_model

    async def score(self, answer_text: str, expected: object, variables: dict[str, Any]) -> Score:
        question = (
            f"INPUT: {orjson.dumps(variables).decode()}\n"
            f"EXPECTED: {expected if isinstance(expected, str) else orjson.dumps(expected).decode()}\n"
            f"ANSWER: {answer_text}"
        )
        judge_answer = await self._gateway_client.ask(
            self._api_key,
            self._session_id,
            self._judge_model,
            messages=[{"role": "system", "content": JUDGE_SYSTEM_PROMPT}, {"role": "user", "content": question}],
            extra_body={"temperature": 0, "response_format": JUDGE_RESPONSE_FORMAT},
        )
        if judge_answer.error or not judge_answer.text:
            raise JudgeFailedError(judge_answer.error or "the judge gave no answer")
        grade = orjson.loads(judge_answer.text)["score"]
        return Score((grade - 1) / 4, judge_answer.cost_micro_inr)


class JudgeFailedError(Exception):
    pass


def build_scorer(
    scorer_name: str, gateway_client: GatewayClient, api_key: str, session_id: str, judge_model: str | None
) -> Scorer:
    if scorer_name == "llm_judge" and judge_model:
        return LlmJudgeScorer(gateway_client, api_key, session_id, judge_model)
    simple_scorers: dict[str, Scorer] = {"exact": ExactScorer(), "json_fields": JsonFieldsScorer()}
    return simple_scorers[scorer_name]

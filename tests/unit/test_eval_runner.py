import asyncio
import uuid

from eval_runner.eval_runner import EvalRunner, RunnerSettings
from eval_runner.eval_store import ClaimedRun, DatasetItem, EvalResult
from eval_runner.gateway_client import GatewayAnswer
from tomato_common.api_keys import IssuedKey

ITEMS = [
    DatasetItem(uuid.uuid4(), {"text": "great"}, "positive"),
    DatasetItem(uuid.uuid4(), {"text": "bad"}, "negative"),
]


class FakeStore:
    def __init__(self, finished: set[tuple[uuid.UUID, int, str]] | None = None) -> None:
        self.finished = finished or set()
        self.saved: list[EvalResult] = []
        self.status: str | None = None
        self.revoked = False

    async def create_run_key(self, team_id: uuid.UUID, rpm: int) -> IssuedKey:
        return IssuedKey(uuid.uuid4(), "tmt_run")

    async def revoke_key(self, key_id: uuid.UUID) -> None:
        self.revoked = True

    async def finished_results(self, run_id: uuid.UUID) -> set[tuple[uuid.UUID, int, str]]:
        return self.finished

    async def dataset_items(self, dataset_id: uuid.UUID) -> list[DatasetItem]:
        return ITEMS

    async def save_result(self, run_id: uuid.UUID, eval_result: EvalResult) -> None:
        self.saved.append(eval_result)

    async def finish_run(self, run_id: uuid.UUID, status: str, error: str | None = None) -> None:
        self.status = status


class FakeGateway:
    # Version 2 always answers right; "flaky-model" is answered by a fallback model.
    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []

    async def ask(self, api_key: str, session_id: str, model: str, **request: object) -> GatewayAnswer:
        self.calls.append((model, str(request.get("prompt_reference"))))
        if model == "flaky-model":
            return GatewayAnswer("positive", 10.0, 5, "other-model")
        prompt_variables, prompt_reference = request["prompt_variables"], str(request["prompt_reference"])
        right = "positive" if isinstance(prompt_variables, dict) and prompt_variables["text"] == "great" else "negative"
        text = right if prompt_reference.endswith("@2") else "positive"
        return GatewayAnswer(text, 20.0, 100, model)


def make_run(models: list[str]) -> ClaimedRun:
    return ClaimedRun(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), "sentiment", [1, 2], models, "exact", None)


def make_runner(store: FakeStore, gateway: FakeGateway) -> EvalRunner:
    return EvalRunner(store, gateway, RunnerSettings(concurrency=2, poll_interval_s=0.1, run_key_rpm=60))  # type: ignore[arg-type]


async def test_every_item_version_and_model_is_scored() -> None:
    store, gateway = FakeStore(), FakeGateway()
    await make_runner(store, gateway).run_one(make_run(["model-a"]))
    scores = {(result.prompt_version, result.item_id): result.score for result in store.saved}
    assert scores[(1, ITEMS[0].item_id)] == 1.0
    assert scores[(1, ITEMS[1].item_id)] == 0.0
    assert scores[(2, ITEMS[0].item_id)] == 1.0
    assert scores[(2, ITEMS[1].item_id)] == 1.0
    assert ("model-a", "sentiment@2") in gateway.calls
    assert store.status == "done"
    assert store.revoked


async def test_fallback_answer_counts_as_a_failure_not_a_score() -> None:
    store = FakeStore()
    await make_runner(store, FakeGateway()).run_one(make_run(["flaky-model"]))
    assert all(result.score is None and "fallback" in (result.error or "") for result in store.saved)


async def test_resumed_run_skips_finished_calls() -> None:
    store, gateway = FakeStore({(ITEMS[0].item_id, 1, "model-a")}), FakeGateway()
    await make_runner(store, gateway).run_one(make_run(["model-a"]))
    assert len(gateway.calls) == 3


class FlakyStore(FakeStore):
    # The first claim and the first key both fail, as if Postgres timed out once.
    def __init__(self) -> None:
        super().__init__()
        self.claims = 0
        self.key_attempts = 0
        self.run = make_run(["model-a"])

    async def claim_next_run(self) -> ClaimedRun | None:
        self.claims += 1
        if self.claims == 1:
            raise TimeoutError("database timed out")
        return self.run if self.claims == 2 else None

    async def create_run_key(self, team_id: uuid.UUID, rpm: int) -> IssuedKey:
        self.key_attempts += 1
        raise ConnectionResetError("database went away")

    async def requeue_interrupted_runs(self) -> None:
        return None


async def test_database_errors_fail_the_run_but_never_stop_the_runner() -> None:
    store = FlakyStore()
    runner = make_runner(store, FakeGateway())
    await runner.start()
    await asyncio.sleep(0.35)
    await runner.stop()

    assert store.key_attempts == 1
    assert store.status == "failed"
    assert store.claims >= 3

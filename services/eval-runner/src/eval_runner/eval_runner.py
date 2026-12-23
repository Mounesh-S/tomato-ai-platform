import asyncio
import contextlib
import logging
from dataclasses import dataclass

from eval_runner.eval_store import ClaimedRun, DatasetItem, EvalResult, EvalStore
from eval_runner.gateway_client import GatewayClient
from eval_runner.scorers import JudgeFailedError, Scorer, build_scorer

logger = logging.getLogger("eval_runner")

MAX_RUN_ERROR_LENGTH = 300


@dataclass(frozen=True, slots=True)
class RunnerSettings:
    concurrency: int
    poll_interval_s: float
    run_key_rpm: int


@dataclass(frozen=True, slots=True)
class EvalCall:
    item: DatasetItem
    prompt_version: int
    model_id: str


class EvalRunner:
    # Takes queued runs one at a time and tries every item with each prompt version on each model.
    def __init__(self, eval_store: EvalStore, gateway_client: GatewayClient, runner_settings: RunnerSettings) -> None:
        self._eval_store = eval_store
        self._gateway_client = gateway_client
        self._settings = runner_settings
        self._runner_task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        await self._eval_store.requeue_interrupted_runs()
        self._runner_task = asyncio.create_task(self._run_forever())

    async def stop(self) -> None:
        if self._runner_task is not None:
            self._runner_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._runner_task

    async def _run_forever(self) -> None:
        while True:
            try:
                claimed_run = await self._eval_store.claim_next_run()
                if claimed_run is not None:
                    await self.run_one(claimed_run)
                    continue
            except Exception:
                # One database hiccup must not stop evals for good; the next poll tries again.
                logger.exception("eval loop step failed")
            await asyncio.sleep(self._settings.poll_interval_s)

    async def run_one(self, claimed_run: ClaimedRun) -> None:
        run_key = None
        try:
            run_key = await self._eval_store.create_run_key(claimed_run.team_id, self._settings.run_key_rpm)
            session_id = f"eval-run-{claimed_run.run_id}"
            scorer = build_scorer(
                claimed_run.scorer, self._gateway_client, run_key.plain_key, session_id, claimed_run.judge_model
            )
            finished = await self._eval_store.finished_results(claimed_run.run_id)
            # A run cut off by a restart picks up where it stopped instead of paying again.
            calls = [
                EvalCall(item, prompt_version, model_id)
                for item in await self._eval_store.dataset_items(claimed_run.dataset_id)
                for prompt_version in claimed_run.prompt_versions
                for model_id in claimed_run.models
                if (item.item_id, prompt_version, model_id) not in finished
            ]
            call_slots = asyncio.Semaphore(self._settings.concurrency)

            async def evaluate_in_slot(eval_call: EvalCall) -> None:
                async with call_slots:
                    eval_result = await self._evaluate(claimed_run, eval_call, scorer, run_key.plain_key, session_id)
                    await self._eval_store.save_result(claimed_run.run_id, eval_result)

            await asyncio.gather(*(evaluate_in_slot(eval_call) for eval_call in calls))
            await self._eval_store.finish_run(claimed_run.run_id, "done")
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # Whatever went wrong, the run must not stay "running" forever.
            logger.exception("eval run %s failed", claimed_run.run_id)
            await self._eval_store.finish_run(claimed_run.run_id, "failed", repr(error)[:MAX_RUN_ERROR_LENGTH])
        finally:
            if run_key is not None:
                await self._eval_store.revoke_key(run_key.key_id)

    async def _evaluate(
        self, claimed_run: ClaimedRun, eval_call: EvalCall, scorer: Scorer, api_key: str, session_id: str
    ) -> EvalResult:
        answer = await self._gateway_client.ask(
            api_key,
            session_id,
            eval_call.model_id,
            prompt_reference=f"{claimed_run.prompt_name}@{eval_call.prompt_version}",
            prompt_variables=eval_call.item.variables,
        )
        error = answer.error
        if error is None and answer.answering_model != eval_call.model_id:
            # A fallback answer would credit the wrong model, so it counts as a failure here.
            error = f"answered by fallback model {answer.answering_model}"
        if error is None and not answer.text:
            error = "empty answer"
        score_value, judge_cost = None, 0
        if error is None and answer.text:
            try:
                score = await scorer.score(answer.text, eval_call.item.expected, eval_call.item.variables)
                score_value, judge_cost = score.value, score.judge_cost_micro_inr
            except (JudgeFailedError, KeyError, TypeError, ValueError) as score_error:
                error = f"could not score: {score_error}"
        return EvalResult(
            item_id=eval_call.item.item_id,
            prompt_version=eval_call.prompt_version,
            model_id=eval_call.model_id,
            output=answer.text,
            score=score_value,
            latency_ms=answer.latency_ms,
            cost_micro_inr=answer.cost_micro_inr,
            judge_cost_micro_inr=judge_cost,
            error=error,
        )

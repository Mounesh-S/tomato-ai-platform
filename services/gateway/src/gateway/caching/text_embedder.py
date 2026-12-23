import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Protocol

from fastembed import TextEmbedding


class EmbedderBusyError(RuntimeError):
    """The embedder already has as many questions waiting as allowed."""


class TextEmbedder(Protocol):
    async def embed(self, text: str) -> list[float]: ...


class FastEmbedTextEmbedder:
    # A small local model (no API call, no cost) that turns a question into numbers to compare meaning.
    def __init__(self, model_name: str, model_dir: Path, threads: int, max_pending: int) -> None:
        # The model files are baked into the image, so nothing is downloaded at start-up.
        self._model = TextEmbedding(model_name, cache_dir=str(model_dir), threads=threads, local_files_only=True)
        # One model run at a time: parallel runs only fight over the same few CPUs.
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="embedder")
        self._max_pending = max_pending
        self._pending = 0

    async def embed(self, text: str) -> list[float]:
        # Refusing beats queueing: the cache is an optimisation and must never make a request wait.
        if self._pending >= self._max_pending:
            raise EmbedderBusyError
        self._pending += 1
        try:
            return await asyncio.get_running_loop().run_in_executor(self._executor, self._embed_now, text)
        finally:
            self._pending -= 1

    def _embed_now(self, text: str) -> list[float]:
        embedding = next(iter(self._model.embed([text])))
        return [float(value) for value in embedding]

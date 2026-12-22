import asyncio
from pathlib import Path
from typing import Protocol

from fastembed import TextEmbedding


class TextEmbedder(Protocol):
    async def embed(self, text: str) -> list[float]: ...


class FastEmbedTextEmbedder:
    # A small local model (no API call, no cost) that turns a question into numbers to compare meaning.
    def __init__(self, model_name: str, model_dir: Path, threads: int) -> None:
        # The model files are baked into the image, so nothing is downloaded at start-up.
        self._model = TextEmbedding(model_name, cache_dir=str(model_dir), threads=threads, local_files_only=True)

    async def embed(self, text: str) -> list[float]:
        # Model inference is CPU work, so it runs off the event loop.
        return await asyncio.to_thread(self._embed_now, text)

    def _embed_now(self, text: str) -> list[float]:
        embedding = next(iter(self._model.embed([text])))
        return [float(value) for value in embedding]

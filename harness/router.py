"""
Model router (phase 2).

Each job gets the model that suits it: the orchestrator and planner think with
`main`, workers act with `main-fast`, quick jobs use `small`. Every client the
router hands out shares one request gate, because the Orin answers one request
at a time today; calls beyond the limit wait their turn instead of piling onto
llama.cpp. Raise `max_concurrent_requests` once vLLM is serving.

config.yaml:

    models:
      orchestrator: main
      planner: main
      worker: main-fast
      verifier: main-fast
      small: small
    max_concurrent_requests: 1     # 0 = no limit

A sub-agent role (reader, executor, writer, ...) can be named too; otherwise
roles fall back to `worker`, and anything unnamed falls back to `model`.
"""

import asyncio
from collections.abc import Callable

from harness.client import DEFAULT_MAX_TOKENS, BaseClient, Response, TextChunkFn

# Which config key a job falls back to before the default model.
FALLBACK = {
    "orchestrator": None,
    "planner": "orchestrator",
    "verifier": "worker",
    "synthesizer": "worker",
    "small": None,
}


class RequestGate:
    """A shared limit on in-flight model requests, with a count of who waits."""

    def __init__(self, limit: int = 1):
        self.limit = limit
        self._sem = asyncio.Semaphore(limit) if limit > 0 else None
        self.waiting = 0
        self.active = 0

    async def __aenter__(self):
        if self._sem is not None:
            self.waiting += 1
            try:
                await self._sem.acquire()
            finally:
                self.waiting -= 1
        self.active += 1
        return self

    async def __aexit__(self, *exc):
        self.active -= 1
        if self._sem is not None:
            self._sem.release()


class QueuedClient(BaseClient):
    """Wraps a client so every send() passes through the shared gate."""

    def __init__(self, inner: BaseClient, gate: RequestGate):
        self.inner = inner
        self.gate = gate

    @property
    def model(self) -> str:
        return getattr(self.inner, "model", "")

    async def send(
        self,
        messages: list[dict],
        system: str = "",
        tools: list[dict] | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        on_text_chunk: TextChunkFn | None = None,
    ) -> Response:
        async with self.gate:
            return await self.inner.send(messages, system=system, tools=tools,
                                         max_tokens=max_tokens, on_text_chunk=on_text_chunk)

    def count_tokens(self, messages: list[dict], system: str = "") -> int:
        return self.inner.count_tokens(messages, system)


class ModelRouter:
    """
    Hands out one queued client per model name. `make(model)` builds a raw
    client for a model; clients are cached so jobs on the same model share one.
    """

    def __init__(
        self,
        default_model: str,
        make: Callable[[str], BaseClient],
        models: dict[str, str] | None = None,
        max_concurrent: int = 1,
    ):
        self.default_model = default_model
        self.models = {k: v for k, v in (models or {}).items() if v}
        self.gate = RequestGate(max_concurrent)
        self._make = make
        self._clients: dict[str, QueuedClient] = {}

    def model_for(self, job: str = "") -> str:
        key = job or "worker"
        seen = set()
        while key and key not in seen:
            seen.add(key)
            if key in self.models:
                return self.models[key]
            key = FALLBACK.get(key, "worker" if key != "worker" else None)
        return self.default_model

    def client(self, model: str) -> QueuedClient:
        if model not in self._clients:
            self._clients[model] = QueuedClient(self._make(model), self.gate)
        return self._clients[model]

    def for_role(self, job: str = "") -> QueuedClient:
        return self.client(self.model_for(job))

    def describe(self) -> dict[str, str]:
        jobs = ["orchestrator", "planner", "worker", "verifier", "small"]
        jobs += [k for k in self.models if k not in jobs]
        return {j: self.model_for(j) for j in jobs}

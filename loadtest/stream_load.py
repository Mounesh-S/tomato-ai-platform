"""Load test: many concurrent streaming chat requests against a gateway backed by the mock provider.

Run it against a mock-only stack (see loadtest/README.md):
    ADMIN_PASSWORD=... uv run python loadtest/stream_load.py --base-url http://localhost:8090

Client-side numbers include the mock's fixed latency; the gateway's own overhead (time before the
answer starts that was not spent waiting on a provider) is read back from the gateway's traces.
"""

import argparse
import asyncio
import os
import statistics
import time
from dataclasses import dataclass

import httpx

TRACE_FLUSH_WAIT_S = 4.0
QUESTIONS = [
    "Summarise why unit tests help a team ship faster",
    "Explain idempotency keys for payment APIs",
    "List three causes of slow database queries",
    "How does a circuit breaker protect a service",
    "What is the difference between p50 and p95 latency",
]


@dataclass(frozen=True, slots=True)
class StreamResult:
    ok: bool
    first_chunk_ms: float
    total_ms: float
    chunks: int


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(fraction * (len(ordered) - 1)))] if ordered else 0.0


async def one_stream(client: httpx.AsyncClient, headers: dict[str, str], request_number: int) -> StreamResult:
    # Each request is different, so the semantic cache has to embed and search but cannot answer.
    body = {
        "model": "auto",
        "stream": True,
        "messages": [
            {"role": "user", "content": f"{QUESTIONS[request_number % len(QUESTIONS)]} (case {request_number})"}
        ],
    }
    started = time.perf_counter()
    first_chunk_ms, chunks = 0.0, 0
    try:
        async with client.stream("POST", "/v1/chat/completions", json=body, headers=headers) as response:
            if response.status_code != 200:
                await response.aread()
                return StreamResult(False, 0.0, (time.perf_counter() - started) * 1000, 0)
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                if not chunks:
                    first_chunk_ms = (time.perf_counter() - started) * 1000
                chunks += 1
                if line.strip() == "data: [DONE]":
                    return StreamResult(True, first_chunk_ms, (time.perf_counter() - started) * 1000, chunks)
    except httpx.HTTPError:
        pass
    return StreamResult(False, first_chunk_ms, (time.perf_counter() - started) * 1000, chunks)


async def run(
    base_url: str, concurrency: int, total_requests: int, warmup_requests: int, admin_password: str, *, use_cache: bool
) -> None:
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    async with httpx.AsyncClient(base_url=base_url, timeout=60, limits=limits) as client:
        admin_headers = await sign_in(client, admin_password)
        # Separate teams, so the overhead read back afterwards covers the measured run only.
        warmup_team, measured_team = [
            await create_team(client, admin_headers, f"loadtest-{part}-{int(time.time())}", use_cache=use_cache)
            for part in ("warmup", "measured")
        ]
        await asyncio.sleep(2.5)  # the gateway picks up new teams on its next config poll

        # Opens database connections and loads the model, so cold-start costs don't count as overhead.
        await send_streams(client, warmup_team[1], concurrency, warmup_requests)
        test_started = time.perf_counter()
        results = await send_streams(client, measured_team[1], concurrency, total_requests)
        wall_s = time.perf_counter() - test_started

        await asyncio.sleep(TRACE_FLUSH_WAIT_S)
        overview = (
            await client.get(
                "/api/admin/overview",
                params={"window_minutes": 10, "team_id": measured_team[0]},
                headers=admin_headers,
            )
        ).json()

    succeeded = [result for result in results if result.ok]
    first_chunks = [result.first_chunk_ms for result in succeeded]
    totals = [result.total_ms for result in succeeded]
    rows = [
        ("Concurrent streams", concurrency),
        ("Semantic cache", "on" if use_cache else "bypassed"),
        ("Requests (ok / total)", f"{len(succeeded)} / {total_requests}"),
        ("Throughput", f"{total_requests / wall_s:.0f} streams/s"),
        ("First chunk p50 / p95 (client, incl. mock)", p50_p95(first_chunks, ".0f")),
        ("Full stream p50 / p95 (client, incl. mock)", p50_p95(totals, ".0f")),
        (
            "Gateway overhead p50 / p95 (from traces)",
            f"{overview['overhead_p50_ms']:.1f} / {overview['overhead_p95_ms']:.1f} ms",
        ),
    ]
    for label, value in rows:
        print(f"| {label} | {value} |")


def p50_p95(values: list[float], number_format: str) -> str:
    return f"{statistics.median(values):{number_format}} / {percentile(values, 0.95):{number_format}} ms"


async def create_team(
    client: httpx.AsyncClient, admin_headers: dict[str, str], name: str, *, use_cache: bool
) -> tuple[str, dict[str, str]]:
    team = await client.post("/api/admin/teams", json={"name": name, "rpm": 100_000}, headers=admin_headers)
    team.raise_for_status()
    headers = {"Authorization": f"Bearer {team.json()['api_key']}"}
    if not use_cache:
        headers["X-Tomato-Cache"] = "bypass"
    return team.json()["team_id"], headers


async def send_streams(
    client: httpx.AsyncClient, headers: dict[str, str], concurrency: int, total_requests: int
) -> list[StreamResult]:
    gate = asyncio.Semaphore(concurrency)

    async def limited(request_number: int) -> StreamResult:
        async with gate:
            return await one_stream(client, headers, request_number)

    return await asyncio.gather(*(limited(number) for number in range(total_requests)))


async def sign_in(client: httpx.AsyncClient, admin_password: str) -> dict[str, str]:
    headers = {"X-Tomato-Admin": "1"}
    login = await client.post("/api/admin/login", json={"password": admin_password}, headers=headers)
    login.raise_for_status()
    # The session cookie is Secure-only; over plain http on localhost it has to be passed on by hand.
    return {**headers, "Cookie": f"tomato_admin={login.cookies['tomato_admin']}"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-url", default="http://localhost:8090")
    parser.add_argument("--streams", type=int, default=50, help="concurrent streams")
    parser.add_argument("--requests", type=int, default=500, help="total requests")
    parser.add_argument("--warmup", type=int, default=100, help="requests sent first and left out of the results")
    parser.add_argument("--no-cache", action="store_true", help="skip the semantic cache, to see what it costs")
    arguments = parser.parse_args()
    admin_password = os.environ.get("ADMIN_PASSWORD", "")
    if not admin_password:
        raise SystemExit("Set ADMIN_PASSWORD to the stack's admin password; the test reads overhead from traces.")
    asyncio.run(
        run(
            arguments.base_url,
            arguments.streams,
            arguments.requests,
            arguments.warmup,
            admin_password,
            use_cache=not arguments.no_cache,
        )
    )


if __name__ == "__main__":
    main()

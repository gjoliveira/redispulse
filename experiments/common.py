"""Shared harness for the RedisPulse benchmarks.

Provides the pieces every benchmark needs: an isolated Redis connection (with
a guard against the development instance), fast bulk seeding of events, a
timing loop with warm-up, percentile statistics, and result output.

The benchmarks measure design trade-offs analysed in docs/m2/a4-redis-design.md
(E2 indexing, E3 metrics). Results are illustrative single-machine numbers, not
absolute performance guarantees.
"""

import json
import platform
import random
import re
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

import redis

from app.redis_events import RedisEventStore

MINUTE_MS = 60_000
DEFAULT_URL = "redis://localhost:6380/0"   # the ephemeral test Redis
INDEX = "idx:events"
RESULTS_DIR = Path(__file__).parent / "results"


# --- connection -------------------------------------------------------------

def connect(url: str = DEFAULT_URL, force: bool = False) -> redis.Redis:
    """Connect to the benchmark Redis, refusing the dev instance by default.

    Benchmarks flush the database, so running them against the development
    Redis (port 6379) would wipe real data. We require --force to allow it.
    """
    client = redis.Redis.from_url(url, decode_responses=True)
    port = client.connection_pool.connection_kwargs.get("port")
    if port == 6379 and not force:
        raise SystemExit(
            f"Refusing to benchmark against {url} (looks like the dev Redis, "
            "which the benchmark would FLUSH). Start the test Redis with\n"
            "    docker compose -f compose.test.yaml up -d\n"
            "and use the default URL, or pass --force if you really mean it."
        )
    client.ping()
    return client


def now_ms() -> int:
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def escape_tag(value: str) -> str:
    """Escape a value for a Redis Search TAG filter, as the app does.

    Characters like '-' are special in the query parser, so a version id such
    as 'bench-v1' must be written '@version_id:{bench\\-v1}'.
    """
    return re.sub(r"([^A-Za-z0-9_])", r"\\\1", value)


# --- seeding ----------------------------------------------------------------

ERROR_MSG = "Upstream timeout after 30 seconds"


def seed_events(
    client: redis.Redis,
    version_id: str,
    model_id: str,
    n: int,
    window_minutes: int,
    end_ms: int,
    error_rate: float = 0.05,
    seed: int = 42,
) -> None:
    """Bulk-create ``n`` events spread evenly across the last
    ``window_minutes`` minutes (newest at ``end_ms``), plus the model, the
    version, and the per-minute metric buckets.

    This is a lean writer (pipelined, no per-event TTL or usage markers): it
    reproduces the structures the read benchmarks exercise — the version
    Stream, the indexed event Hashes, and the metric buckets — without the
    full ingestion transaction, so seeding 50k events stays fast.
    """
    client.hset(
        f"model:{model_id}",
        mapping={
            "model_id": model_id, "name": "Benchmark model",
            "description": "seeded by experiments", "created_at_ms": 0,
            "status": "active",
        },
    )
    client.sadd("models", model_id)
    client.hset(
        f"version:{version_id}",
        mapping={
            "version_id": version_id, "model_id": model_id,
            "version_label": "bench", "created_at_ms": 0, "status": "active",
        },
    )
    client.sadd(f"versions:{model_id}", version_id)

    rng = random.Random(seed)
    span = window_minutes * MINUTE_MS
    denom = max(n - 1, 1)

    pipe = client.pipeline(transaction=False)
    for i in range(n):
        # Oldest at end - span, newest at end.
        ts = end_ms - span + (span * i) // denom
        minute = (ts // MINUTE_MS) * MINUTE_MS
        latency = round(rng.uniform(50.0, 1500.0), 2)
        is_error = rng.random() < error_rate
        status = "error" if is_error else "success"
        rid = f"{version_id}-{i:06d}"

        fields = {
            "request_id": rid, "model_id": model_id, "version_id": version_id,
            "timestamp_ms": ts, "input_tokens": 100, "output_tokens": 50,
            "latency_ms": latency, "status": status,
        }
        if is_error:
            fields["error_type"] = "timeout"
            fields["error_message"] = ERROR_MSG

        pipe.hset(f"event:{rid}", mapping=fields)
        pipe.xadd(f"events:{version_id}", fields)
        pipe.hincrby(f"metrics:{version_id}:{minute}", "total", 1)
        pipe.hincrbyfloat(f"metrics:{version_id}:{minute}", "latency_sum_ms", latency)
        if is_error:
            pipe.hincrby(f"metrics:{version_id}:{minute}", "errors", 1)

        if (i + 1) % 5000 == 0:
            pipe.execute()
            pipe = client.pipeline(transaction=False)
    pipe.execute()


def ensure_index(client: redis.Redis) -> None:
    RedisEventStore(client).ensure_search_index()


def wait_for_index(client: redis.Redis, expected_docs: int, timeout_s: float = 60.0) -> None:
    """Block until Redis Search has finished indexing the seeded hashes.

    FT.CREATE indexes in the background, so a benchmark must wait or it would
    time a half-built index.
    """
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        info = client.ft(INDEX).info()
        indexing = float(info.get("indexing", 0))
        num_docs = int(info.get("num_docs", 0))
        if indexing == 0 and num_docs >= expected_docs:
            return
        time.sleep(0.05)
    raise SystemExit("Timed out waiting for the Search index to build")


# --- timing and statistics --------------------------------------------------

def measure(fn, reps: int, warmup: int) -> list[int]:
    """Run ``fn`` ``warmup`` times (discarded) then ``reps`` times, returning
    per-call durations in nanoseconds."""
    for _ in range(warmup):
        fn()
    durations = []
    for _ in range(reps):
        start = time.perf_counter_ns()
        fn()
        durations.append(time.perf_counter_ns() - start)
    return durations


def _percentile(values: list[float], q: float) -> float:
    """Exact percentile by linear interpolation (R-7), matching the app."""
    s = sorted(values)
    n = len(s)
    if n == 1:
        return s[0]
    rank = (n - 1) * q
    low = int(rank)
    high = min(low + 1, n - 1)
    return s[low] + (s[high] - s[low]) * (rank - low)


def summarize(durations_ns: list[int]) -> dict:
    """Reduce raw nanosecond timings to microsecond summary statistics."""
    us = [d / 1000.0 for d in durations_ns]
    return {
        "median_us": round(statistics.median(us), 1),
        "p95_us": round(_percentile(us, 0.95), 1),
        "mean_us": round(statistics.fmean(us), 1),
        "min_us": round(min(us), 1),
    }


# --- output -----------------------------------------------------------------

def env_info(client: redis.Redis, reps: int, warmup: int) -> dict:
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "redis_version": client.info("server").get("redis_version"),
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "reps": reps,
        "warmup": warmup,
    }


def save_json(name: str, payload: dict) -> Path:
    RESULTS_DIR.mkdir(exist_ok=True)
    path = RESULTS_DIR / f"{name}.json"
    path.write_text(json.dumps(payload, indent=2))
    return path


def markdown_table(headers: list[str], rows: list[list]) -> str:
    """Render a simple Markdown table from headers and row values."""
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(str(c) for c in row) + " |")
    return "\n".join(lines)

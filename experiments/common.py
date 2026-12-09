"""Shared harness for the RedisPulse benchmarks.

Provides the pieces every benchmark needs: an isolated Redis connection (with
a guard against the development instance), fast bulk seeding of events, a
timing loop with warm-up, the robust protocol shared by all benchmarks
(independent trials, shuffled method order, bootstrap confidence intervals,
Mann-Whitney U tests), memory measurement, and result output.

The benchmarks measure design trade-offs analysed in docs/m2/a4-redis-design.md
(E2 indexing, E3 metrics). Results are illustrative single-machine numbers, not
absolute performance guarantees.
"""

import json
import math
import platform
import random
import re
import statistics
import time
from datetime import datetime, timezone
from functools import lru_cache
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


# --- robust protocol: trials, confidence intervals, significance -----------
#
# Every benchmark follows the same protocol: each configuration is run in
# several independent trials (fresh data, new seed), the methods are timed
# in a shuffled order inside each trial, and a trial contributes one value:
# the median of its timed calls. Trial medians are then summarised with a
# bootstrap confidence interval and compared with a Mann-Whitney U test.
# Pure Python, so the benchmarks need no extra dependencies.

BOOTSTRAP_RESAMPLES = 10_000


def measure_trial(methods: dict, reps: int, warmup: int, rng) -> dict:
    """Time every method once, in a random order; return each method's
    median call duration in microseconds."""
    order = list(methods)
    rng.shuffle(order)
    return {
        name: statistics.median(measure(methods[name], reps, warmup)) / 1000
        for name in order
    }


def bootstrap_ci(values: list[float], rng, stat=statistics.median) -> tuple[float, float]:
    """95% percentile-bootstrap confidence interval of ``stat``."""
    boots = sorted(
        stat([rng.choice(values) for _ in values])
        for _ in range(BOOTSTRAP_RESAMPLES)
    )
    return boots[int(0.025 * len(boots))], boots[int(0.975 * len(boots)) - 1]


def summarize_trials(values: list[float], rng) -> dict:
    """Median of the trial medians with its 95% bootstrap CI (µs)."""
    low, high = bootstrap_ci(values, rng)
    return {
        "median_us": round(statistics.median(values), 1),
        "ci95_us": [round(low, 1), round(high, 1)],
        "trials_us": [round(v, 1) for v in values],
    }


@lru_cache(maxsize=None)
def _u_counts(m: int, n: int) -> tuple:
    """How many orderings of two samples (sizes m, n, no ties) give each
    value of U; index u -> count. Standard recursion on the largest value."""
    if m == 0 or n == 0:
        return (1,)
    counts = [0] * (m * n + 1)
    for u, c in enumerate(_u_counts(m - 1, n)):   # largest value is from x
        counts[u + n] += c
    for u, c in enumerate(_u_counts(m, n - 1)):   # largest value is from y
        counts[u] += c
    return tuple(counts)


def mann_whitney(x: list[float], y: list[float]) -> tuple[float, float]:
    """Exact two-sided Mann-Whitney U test. Returns (U of x, p-value).

    Exact distribution assuming no ties (continuous timings); with 10 vs 10
    trials the smallest attainable p-value is 2 / C(20, 10) ≈ 1.08e-5.
    """
    u = sum(1.0 if a > b else 0.5 if a == b else 0.0 for a in x for b in y)
    counts = _u_counts(len(x), len(y))
    total = sum(counts)
    lower = sum(counts[: int(math.floor(u)) + 1]) / total
    upper = sum(counts[int(math.ceil(u)):]) / total
    return u, min(1.0, 2 * min(lower, upper))


def compare(slower: list[float], faster: list[float], rng) -> dict:
    """Effect size and significance of ``slower`` vs ``faster`` trial medians:
    the ratio of medians with its bootstrap 95% CI, and Mann-Whitney U / p."""
    boots = sorted(
        statistics.median([rng.choice(slower) for _ in slower])
        / statistics.median([rng.choice(faster) for _ in faster])
        for _ in range(BOOTSTRAP_RESAMPLES)
    )
    u, p = mann_whitney(slower, faster)
    return {
        "ratio": round(statistics.median(slower) / statistics.median(faster), 3),
        "ratio_ci95": [round(boots[int(0.025 * len(boots))], 3),
                       round(boots[int(0.975 * len(boots)) - 1], 3)],
        "U": u,
        "max_U": len(slower) * len(faster),
        "p_value": p,
    }


def fmt_ci(summary: dict, scale: float = 1.0, digits: int = 1) -> str:
    """'median [low, high]' for a summarize_trials result, optionally scaled."""
    m = round(summary["median_us"] / scale, digits)
    lo, hi = (round(v / scale, digits) for v in summary["ci95_us"])
    return f"{m} [{lo}, {hi}]"


def fmt_compare(c: dict) -> list:
    """Table cells for a compare() result."""
    return [f"{c['ratio']:.2f}× [{c['ratio_ci95'][0]:.2f}, {c['ratio_ci95'][1]:.2f}]",
            f"{c['U']:g} / {c['max_U']}", f"{c['p_value']:.1e}"]


def protocol_info(args) -> dict:
    return {
        "trials": args.trials, "reps_per_trial": args.reps,
        "warmup": args.warmup, "bootstrap_resamples": BOOTSTRAP_RESAMPLES,
        "method_order": "shuffled per trial",
        "statistic": "median of trial medians, 95% percentile-bootstrap CI; "
                     "exact two-sided Mann-Whitney U on trial medians",
    }


# --- memory -----------------------------------------------------------------

def memory_of(client: redis.Redis, pattern: str) -> tuple[int, int]:
    """Total bytes (exact MEMORY USAGE) and count of the keys matching
    ``pattern``."""
    keys = list(client.scan_iter(match=pattern, count=1000))
    pipe = client.pipeline(transaction=False)
    for key in keys:
        pipe.memory_usage(key, samples=0)
    return sum(v or 0 for v in pipe.execute()), len(keys)


def index_memory_bytes(client: redis.Redis) -> int:
    """Memory of the Search index, from FT.INFO."""
    info = client.ft(INDEX).info()
    if "total_index_memory_sz_mb" in info:
        return int(float(info["total_index_memory_sz_mb"]) * 1024 * 1024)
    mb = sum(float(v) for k, v in info.items()
             if isinstance(k, str) and k.endswith(("_sz_mb", "_size_mb")))
    return int(mb * 1024 * 1024)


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

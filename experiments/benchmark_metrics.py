"""Benchmark 2 — Monitoring metrics: computed on demand vs pre-aggregated (Q4, Q9, §5.6).

Goal: have Redis compute every monitoring metric — request count, error
count/rate, average latency, throughput and p50/p95/p99 latency — and choose
the design by measuring both sides of the trade-off. Option letters follow
docs/m2/a4-redis-design.md §5.6.

  * Option B — on demand: one FT.AGGREGATE over the window's raw events
    (COUNT, SUM of an is_error flag, AVG and QUANTILE reducers, APPLY for the
    rates). Nothing extra is maintained at write time.

  * Option C — pre-aggregated (the application's implementation): per-minute
    counter Hashes plus a per-minute latency t-digest, combined by the
    ``window_metrics`` Redis Function (app/redis_functions.lua). Measured
    through the real RedisEventStore.get_metrics.

  * Option A (baseline) — the application before C: per-minute Hashes summed
    in Python and exact percentiles from FT.SEARCH + sort in Python.

Four measurements, over a fixed 60-minute window:

  1. Reads: cost of the full metric set vs events in the window.
  2. Writes: per-event cost of what each design maintains — event only (B),
     + counters (A), + counters + t-digest (C) — and of the real
     ``ingest_event`` (validation + transaction + C's aggregates), for
     several amounts of data already stored.
  3. Accuracy: B's and C's percentiles vs exact values, over ``--acc-seeds``
     seeds x three latency distributions.
  4. Memory: MEMORY USAGE of the structures each design relies on.

Reads and writes follow the shared protocol (experiments/common.py):
``--trials`` independent trials (fresh data, new seed, shuffled method
order), median of trial medians with a 95% bootstrap CI, exact Mann-Whitney U
test and speed ratio for B vs C.

    python -m experiments.benchmark_metrics
"""

import argparse
import itertools
import math
import random
import statistics

from redis.commands.search.query import Query

from app.redis_events import DIGEST_RETENTION_S, METRICS_RETENTION_S, RedisEventStore
from app.schemas import InferenceEvent
from experiments import common

MODEL = "bench-model"
VERSION = "bench-v1"
WINDOW_MINUTES = 60
QUANTILES = (("p50", 0.50), ("p95", 0.95), ("p99", 0.99))
TIMEOUT_MS = 5000.0

READ_METHODS = {"B": "B: FT.AGGREGATE", "C": "C: t-digest + Function",
                "A": "A: FT.SEARCH + Python (baseline)"}
WRITE_METHODS = {"B": "B: event only", "A": "A: + counters",
                 "C": "C: + counters + t-digest", "ingest": "real ingest_event (C)"}


def metrics_key(minute: int) -> str:
    return f"metrics:{VERSION}:{minute}"


def digest_key(minute: int) -> str:
    return f"latency:{VERSION}:{minute}"


# --- latency distributions ----------------------------------------------------

def simulator_like(rng):
    """Shaped like the simulator: right-skewed generations, ~3% fast
    rejections, a tail clipped at the 5 s timeout."""
    if rng.random() < 0.03:
        return round(rng.uniform(5, 30), 2), True
    latency = rng.lognormvariate(math.log(800), 0.6)
    if latency > TIMEOUT_MS:
        return TIMEOUT_MS, True
    return round(latency, 2), False


def uniform(rng):
    """Flat 50–1500 ms, 5% errors."""
    return round(rng.uniform(50, 1500), 2), rng.random() < 0.05


def bimodal(rng):
    """Two request classes: 90% short (~300 ms), 10% long (~3 s), 5% errors.
    Puts p95/p99 inside the second mode, a hard case for sketches."""
    if rng.random() < 0.9:
        latency = rng.lognormvariate(math.log(300), 0.4)
    else:
        latency = rng.lognormvariate(math.log(3000), 0.3)
    return round(latency, 2), rng.random() < 0.05


DISTRIBUTIONS = {"simulator-like": simulator_like, "uniform": uniform,
                 "bimodal": bimodal}


# --- seeding ------------------------------------------------------------------

def seed(client, store, n, end_ms, seed_value, distribution=simulator_like):
    """Create ``n`` events spread over the last WINDOW_MINUTES minutes with
    every structure the three options read: indexed event Hashes, the version
    Stream, per-minute counter Hashes and per-minute t-digests (filled with
    the application's own ``record_latency`` function, one event at a time).

    Returns (timestamp_ms, latency_ms, is_error) for every event.
    """
    client.hset(f"model:{MODEL}", mapping={
        "model_id": MODEL, "name": "Benchmark model",
        "description": "seeded by experiments", "created_at_ms": 0,
        "status": "active",
    })
    client.hset(f"version:{VERSION}", mapping={
        "version_id": VERSION, "model_id": MODEL, "version_label": "bench",
        "created_at_ms": 0, "status": "active",
    })
    store.ensure_functions()

    rng = random.Random(seed_value)
    span = WINDOW_MINUTES * common.MINUTE_MS
    denom = max(n - 1, 1)
    events = []

    pipe = client.pipeline(transaction=False)
    for i in range(n):
        ts = end_ms - span + (span * i) // denom
        minute = (ts // common.MINUTE_MS) * common.MINUTE_MS
        latency, is_error = distribution(rng)
        rid = f"{VERSION}-{i:06d}"
        fields = {
            "request_id": rid, "model_id": MODEL, "version_id": VERSION,
            "timestamp_ms": ts, "input_tokens": 100, "output_tokens": 50,
            "latency_ms": latency, "status": "error" if is_error else "success",
        }
        pipe.hset(f"event:{rid}", mapping=fields)
        pipe.xadd(f"events:{VERSION}", fields)
        pipe.hincrby(metrics_key(minute), "total", 1)
        pipe.hincrbyfloat(metrics_key(minute), "latency_sum_ms", latency)
        if is_error:
            pipe.hincrby(metrics_key(minute), "errors", 1)
        pipe.execute_command("FCALL", "record_latency", 1, digest_key(minute),
                             latency, minute // 1000 + DIGEST_RETENTION_S + 60)
        events.append((ts, latency, is_error))
        if (i + 1) % 5000 == 0:
            pipe.execute()
            pipe = client.pipeline(transaction=False)
    pipe.execute()
    return events


def fresh(client, n, seed_value, distribution=simulator_like):
    """Flush, rebuild the index and functions, seed, wait for indexing."""
    client.flushdb()
    store = RedisEventStore(client)
    store.ensure_search_index()
    end = common.now_ms()
    events = seed(client, store, n, end, seed_value, distribution)
    common.wait_for_index(client, expected_docs=n)

    current_minute = (end // common.MINUTE_MS) * common.MINUTE_MS
    window = {
        "end_ms": end,
        "current_minute": current_minute,
        "start_ms": current_minute - (WINDOW_MINUTES - 1) * common.MINUTE_MS,
        "stop_ms": current_minute + common.MINUTE_MS - 1,
    }
    return store, events, window


# --- readers (each returns the full metric set) -------------------------------

def aggregate_reader(client, w):
    """Option B: everything in one FT.AGGREGATE over the raw events."""
    args = [
        common.INDEX,
        f"@version_id:{{{common.escape_tag(VERSION)}}} "
        f"@timestamp_ms:[{w['start_ms']} {w['stop_ms']}]",
        "LOAD", "2", "@status", "@latency_ms",
        "APPLY", "@status == 'error'", "AS", "is_error",
        "GROUPBY", "0",
        "REDUCE", "COUNT", "0", "AS", "request_count",
        "REDUCE", "SUM", "1", "@is_error", "AS", "error_count",
        "REDUCE", "AVG", "1", "@latency_ms", "AS", "average_latency_ms",
        "REDUCE", "QUANTILE", "2", "@latency_ms", "0.5", "AS", "p50_latency_ms",
        "REDUCE", "QUANTILE", "2", "@latency_ms", "0.95", "AS", "p95_latency_ms",
        "REDUCE", "QUANTILE", "2", "@latency_ms", "0.99", "AS", "p99_latency_ms",
        "APPLY", "@error_count / @request_count", "AS", "error_rate",
        "APPLY", f"@request_count / {WINDOW_MINUTES * 60}", "AS", "throughput_rps",
        "DIALECT", "2",
    ]

    def read():
        reply = client.execute_command("FT.AGGREGATE", *args)
        if isinstance(reply, dict):   # RESP3
            return reply["results"][0]["extra_attributes"]
        row = reply[1]                # RESP2
        return dict(zip(row[::2], row[1::2]))
    return read


def tdigest_reader(store, w):
    """Option C: the application's own get_metrics (one FCALL)."""
    def read():
        return store.get_metrics(VERSION, WINDOW_MINUTES, end_ms=w["end_ms"])
    return read


def baseline_reader(client, w):
    """Option A: bucket sums in Python + FT.SEARCH percentiles in Python."""
    keys = [metrics_key(w["current_minute"] - i * common.MINUTE_MS)
            for i in range(WINDOW_MINUTES)]

    def read():
        pipe = client.pipeline()
        for key in keys:
            pipe.hgetall(key)
        buckets = pipe.execute()
        total = sum(int(b.get("total", 0)) for b in buckets)
        query = (
            Query(f"@version_id:{{{common.escape_tag(VERSION)}}} "
                  f"@timestamp_ms:[{w['start_ms']} {w['stop_ms']}]")
            .return_fields("latency_ms")
            .paging(0, total)
            .dialect(2)
        )
        docs = client.ft(common.INDEX).search(query).docs
        values = sorted(float(d.latency_ms) for d in docs)
        return {name: common._percentile(values, q) for name, q in QUANTILES}
    return read


# --- writers (per-event cost of what each design maintains) -------------------

def writer(client, counter, method):
    """B: event only; A: + counters; C: + counters + t-digest."""
    def write():
        i = next(counter)
        ts = common.now_ms() - 1000
        minute = (ts // common.MINUTE_MS) * common.MINUTE_MS
        latency = 250.0 + (i % 100)
        rid = f"{VERSION}-w{method}-{i}"
        fields = {
            "request_id": rid, "model_id": MODEL, "version_id": VERSION,
            "timestamp_ms": ts, "input_tokens": 100, "output_tokens": 50,
            "latency_ms": latency, "status": "success",
        }
        pipe = client.pipeline()
        pipe.hset(f"event:{rid}", mapping=fields)
        pipe.xadd(f"events:{VERSION}", fields)
        if method in ("A", "C"):
            pipe.hincrby(metrics_key(minute), "total", 1)
            pipe.hincrbyfloat(metrics_key(minute), "latency_sum_ms", latency)
            pipe.expireat(metrics_key(minute),
                          minute // 1000 + METRICS_RETENTION_S + 60)
        if method == "C":
            pipe.execute_command("FCALL", "record_latency", 1, digest_key(minute),
                                 latency, minute // 1000 + DIGEST_RETENTION_S + 60)
        pipe.execute()
    return write


def ingest_writer(store, counter):
    """The application's real write path (includes option C's aggregates)."""
    def write():
        i = next(counter)
        store.ingest_event(InferenceEvent(
            request_id=f"{VERSION}-wingest-{i}", model_id=MODEL, version_id=VERSION,
            timestamp_ms=common.now_ms() - 1000, input_tokens=100,
            output_tokens=50, latency_ms=250.0 + (i % 100), status="success",
        ))
    return write


# --- experiment parts ---------------------------------------------------------------

def run_reads(client, args, rng):
    rows = []
    for n in args.sizes:
        trials = {m: [] for m in READ_METHODS}
        memory = None
        for t in range(args.trials):
            print(f"[metrics] reads N={n} trial {t + 1}/{args.trials}", flush=True)
            store, _, w = fresh(client, n, seed_value=1000 * n + t)
            if t == 0:
                memory = {
                    "event_hashes_bytes": common.memory_of(client, "event:*")[0],
                    "stream_bytes": client.memory_usage(f"events:{VERSION}", samples=0) or 0,
                    "search_index_bytes": common.index_memory_bytes(client),
                    "counter_hashes_bytes": common.memory_of(client, "metrics:*")[0],
                    "digests_bytes": common.memory_of(client, "latency:*")[0],
                    "digests": common.memory_of(client, "latency:*")[1],
                }
            result = common.measure_trial(
                {"B": aggregate_reader(client, w), "C": tdigest_reader(store, w),
                 "A": baseline_reader(client, w)},
                args.reps, args.warmup, rng,
            )
            for m, value in result.items():
                trials[m].append(value)
        rows.append({
            "n": n,
            "summary": {m: common.summarize_trials(v, rng) for m, v in trials.items()},
            "b_vs_c": common.compare(trials["B"], trials["C"], rng),
            "memory": memory,
        })
    return rows


def run_writes(client, args, rng):
    rows = []
    for base in args.write_bases:
        trials = {m: [] for m in WRITE_METHODS}
        for t in range(args.trials):
            print(f"[metrics] writes base={base} trial {t + 1}/{args.trials}", flush=True)
            store, _, _ = fresh(client, base, seed_value=7_000_000 + 1000 * base + t)
            counter = itertools.count()
            result = common.measure_trial(
                {"B": writer(client, counter, "B"), "A": writer(client, counter, "A"),
                 "C": writer(client, counter, "C"), "ingest": ingest_writer(store, counter)},
                args.write_reps, args.warmup, rng,
            )
            for m, value in result.items():
                trials[m].append(value)
        rows.append({
            "base_events": base,
            "summary": {m: common.summarize_trials(v, rng) for m, v in trials.items()},
            "c_vs_b": common.compare(trials["C"], trials["B"], rng),
            "c_vs_a": common.compare(trials["C"], trials["A"], rng),
        })
    return rows


def run_accuracy(client, args):
    results = []
    for dist_name, dist in DISTRIBUTIONS.items():
        for n in args.acc_sizes:
            errors = {opt: {name: [] for name, _ in QUANTILES} for opt in ("B", "C")}
            counts_exact = {"B": True, "C": True}
            for s in range(args.acc_seeds):
                print(f"[metrics] accuracy {dist_name} N={n} seed {s + 1}/{args.acc_seeds}",
                      flush=True)
                store, events, w = fresh(client, n, seed_value=s, distribution=dist)
                window = [(lat, err) for ts, lat, err in events
                          if w["start_ms"] <= ts <= w["stop_ms"]]
                latencies = [lat for lat, _ in window]
                exact = {name: common._percentile(latencies, q) for name, q in QUANTILES}

                for opt, result in (("B", aggregate_reader(client, w)()),
                                    ("C", tdigest_reader(store, w)())):
                    counts_exact[opt] &= (
                        int(float(result["request_count"])) == len(window)
                        and int(float(result["error_count"])) == sum(e for _, e in window)
                    )
                    for name, _ in QUANTILES:
                        estimate = float(result[f"{name}_latency_ms"])
                        errors[opt][name].append(
                            abs(estimate - exact[name]) / exact[name] * 100)
            results.append({
                "distribution": dist_name, "n": n, "seeds": args.acc_seeds,
                "counts_exact": counts_exact,
                "relative_error_pct": {
                    opt: {name: {"mean": round(statistics.fmean(v), 2),
                                 "max": round(max(v), 2),
                                 "values": [round(x, 3) for x in v]}
                          for name, v in per.items()}
                    for opt, per in errors.items()
                },
            })
    return results


# --- main -----------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=common.DEFAULT_URL)
    parser.add_argument("--sizes", type=int, nargs="+", default=[1000, 10000, 50000],
                        help="events inside the window (reads)")
    parser.add_argument("--trials", type=int, default=10,
                        help="independent trials per configuration")
    parser.add_argument("--reps", type=int, default=30, help="timed reads per trial")
    parser.add_argument("--warmup", type=int, default=5)
    parser.add_argument("--write-bases", type=int, nargs="+", default=[1000, 10000, 50000],
                        help="events already stored when measuring writes")
    parser.add_argument("--write-reps", type=int, default=200)
    parser.add_argument("--acc-sizes", type=int, nargs="+", default=[1000, 10000, 50000])
    parser.add_argument("--acc-seeds", type=int, default=30)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    client = common.connect(args.url, args.force)
    rng = random.Random(2026)   # method order and bootstrap resampling

    reads = run_reads(client, args, rng)
    writes = run_writes(client, args, rng)
    accuracy = run_accuracy(client, args)

    payload = {
        "benchmark": "metrics",
        "description": "All window metrics in Redis: FT.AGGREGATE (5.6 B) vs "
                       "counters + t-digest + Redis Function (5.6 C), baseline 5.6 A",
        "window_minutes": WINDOW_MINUTES,
        "protocol": {**common.protocol_info(args), "write_reps": args.write_reps,
                     "acc_seeds": args.acc_seeds},
        "env": common.env_info(client, args.reps, args.warmup),
        "reads": reads,
        "writes": writes,
        "accuracy": accuracy,
    }
    path = common.save_json("metrics", payload)

    print(f"\nReads — full metric set, {WINDOW_MINUTES}-minute window: "
          f"ms, median of {args.trials} trial medians [95% CI]\n")
    print(common.markdown_table(
        ["Events"] + list(READ_METHODS.values()),
        [[r["n"]] + [common.fmt_ci(r["summary"][m], 1000, 3) for m in READ_METHODS]
         for r in reads],
    ))
    print("\nB vs C (reads)\n")
    print(common.markdown_table(
        ["Events", "Ratio B/C [95% CI]", "Mann-Whitney U", "p-value"],
        [[r["n"]] + common.fmt_compare(r["b_vs_c"]) for r in reads],
    ))

    print(f"\nWrites — per event: µs, median of {args.trials} trial medians [95% CI]\n")
    print(common.markdown_table(
        ["Stored events"] + list(WRITE_METHODS.values()),
        [[r["base_events"]] + [common.fmt_ci(r["summary"][m]) for m in WRITE_METHODS]
         for r in writes],
    ))
    print("\nC vs B and C vs A (writes)\n")
    print(common.markdown_table(
        ["Stored events", "Ratio C/B [95% CI]", "U", "p", "Ratio C/A [95% CI]", "U", "p"],
        [[r["base_events"]] + common.fmt_compare(r["c_vs_b"]) + common.fmt_compare(r["c_vs_a"])
         for r in writes],
    ))

    print(f"\nAccuracy — relative error vs exact, %, over {args.acc_seeds} seeds (mean / max)\n")
    print(common.markdown_table(
        ["Distribution", "Events", "Option", "counts exact", "p50", "p95", "p99"],
        [[a["distribution"], a["n"], opt, a["counts_exact"][opt]]
         + [f"{a['relative_error_pct'][opt][name]['mean']} / {a['relative_error_pct'][opt][name]['max']}"
            for name, _ in QUANTILES]
         for a in accuracy for opt in ("B", "C")],
    ))

    print("\nMemory — MEMORY USAGE after seeding, KB\n")
    print(common.markdown_table(
        ["Events", "Event Hashes", "Stream", "Search index",
         "Counter Hashes (A, C)", "t-digests (C only)", "Digests"],
        [[r["n"], r["memory"]["event_hashes_bytes"] // 1024,
          r["memory"]["stream_bytes"] // 1024, r["memory"]["search_index_bytes"] // 1024,
          r["memory"]["counter_hashes_bytes"] // 1024, r["memory"]["digests_bytes"] // 1024,
          r["memory"]["digests"]] for r in reads],
    ))
    print(f"\nSaved {path}")


if __name__ == "__main__":
    main()

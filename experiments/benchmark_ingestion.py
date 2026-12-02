"""Benchmark 3 — the write cost of maintaining the aggregates (Q4).

Benchmark 2 shows pre-aggregated metrics are far cheaper to *read*. This is the
other half of that trade-off: what maintaining them *costs on every write*.

We time three write paths for one event, all against an index that is kept up
to date (so each path also pays Search indexing):

  * event-only   : HSET the event Hash + XADD the Stream. No metric counters.
  * with-metrics : event-only plus the per-minute bucket counters (HINCRBY /
                   HINCRBYFLOAT / EXPIREAT) — the pre-aggregation overhead.
  * full ingest  : the real RedisEventStore.ingest_event (WATCH + validation +
                   MULTI/EXEC + XTRIM + usage markers + metrics).

The gap between event-only and with-metrics is the price pre-aggregation pays
per event in exchange for the flat reads measured in benchmark 2.

    python -m experiments.benchmark_ingestion --base 10000 --reps 500
"""

import argparse
import itertools

from app.redis_events import (
    METRICS_RETENTION_S,
    MINUTE_MS,
    RedisEventStore,
)
from app.schemas import InferenceEvent

from experiments import common

MODEL = "bench-model"
VERSION = "bench-v1"


def _fields(rid, ts):
    return {
        "request_id": rid, "model_id": MODEL, "version_id": VERSION,
        "timestamp_ms": ts, "input_tokens": 100, "output_tokens": 50,
        "latency_ms": 250.0, "status": "success",
    }


def event_only_writer(client, counter):
    def write():
        i = next(counter)
        ts = common.now_ms() - 1000
        rid = f"{VERSION}-eo-{i}"
        pipe = client.pipeline()
        pipe.hset(f"event:{rid}", mapping=_fields(rid, ts))
        pipe.xadd(f"events:{VERSION}", _fields(rid, ts))
        pipe.execute()
    return write


def with_metrics_writer(client, counter):
    def write():
        i = next(counter)
        ts = common.now_ms() - 1000
        minute = (ts // MINUTE_MS) * MINUTE_MS
        rid = f"{VERSION}-wm-{i}"
        pipe = client.pipeline()
        pipe.hset(f"event:{rid}", mapping=_fields(rid, ts))
        pipe.xadd(f"events:{VERSION}", _fields(rid, ts))
        pipe.hincrby(f"metrics:{VERSION}:{minute}", "total", 1)
        pipe.hincrbyfloat(f"metrics:{VERSION}:{minute}", "latency_sum_ms", 250.0)
        pipe.expireat(f"metrics:{VERSION}:{minute}", minute // 1000 + METRICS_RETENTION_S + 60)
        pipe.execute()
    return write


def full_ingest_writer(client, counter):
    store = RedisEventStore(client)

    def write():
        i = next(counter)
        event = InferenceEvent(
            request_id=f"{VERSION}-full-{i}", model_id=MODEL, version_id=VERSION,
            timestamp_ms=common.now_ms() - 1000, input_tokens=100,
            output_tokens=50, latency_ms=250.0, status="success",
        )
        store.ingest_event(event)
    return write


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=common.DEFAULT_URL)
    parser.add_argument("--base", type=int, default=10000,
                        help="events pre-loaded so the index/stream are realistic")
    parser.add_argument("--reps", type=int, default=500)
    parser.add_argument("--warmup", type=int, default=50)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    client = common.connect(args.url, args.force)

    print(f"[ingestion] seeding base of {args.base} events...", flush=True)
    client.flushdb()
    common.ensure_index(client)
    common.seed_events(client, VERSION, MODEL, args.base, 60, common.now_ms())
    common.wait_for_index(client, expected_docs=args.base)

    print("[ingestion] measuring...", flush=True)
    counter = itertools.count()
    methods = {
        "event-only": event_only_writer(client, counter),
        "with-metrics": with_metrics_writer(client, counter),
        "full ingest_event": full_ingest_writer(client, counter),
    }
    results = {
        name: common.summarize(common.measure(fn, args.reps, args.warmup))
        for name, fn in methods.items()
    }

    overhead = round(
        results["with-metrics"]["median_us"] - results["event-only"]["median_us"], 1
    )

    payload = {
        "benchmark": "ingestion",
        "description": "Per-event write cost: event-only vs maintaining metrics vs full ingest",
        "base_events": args.base,
        "metrics_overhead_us": overhead,
        "env": common.env_info(client, args.reps, args.warmup),
        "results": results,
    }
    path = common.save_json("ingestion", payload)

    table = common.markdown_table(
        ["Write path", "Median (µs)", "p95 (µs)", "Mean (µs)"],
        [[name, r["median_us"], r["p95_us"], r["mean_us"]] for name, r in results.items()],
    )
    print("\n" + table)
    print(f"\nPre-aggregation overhead (with-metrics - event-only): {overhead} µs/event")
    print(f"\nSaved {path}")


if __name__ == "__main__":
    main()

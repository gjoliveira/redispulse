"""Benchmark 2 — Pre-aggregated vs on-demand metrics (Q9).

The additive window metrics (request count, error count, latency sum) can be
produced three ways over the same window:

  * Pre-aggregated : read the B per-minute metric Hashes and sum them. Cost
                     depends on the number of minutes, not on the events.
  * On-demand scan : FT.SEARCH the window's events and sum in the client. This
                     is the raw-scan baseline; cost grows with events-in-window.
  * Server aggregate: FT.AGGREGATE reduces COUNT/SUM inside Redis. Still reads
                      every matching event, but avoids shipping them out.

We fix the window (60 minutes) and vary how many events fall inside it.
Hypothesis: the pre-aggregated path stays roughly flat while the on-demand
paths grow with the number of events — the cost percentiles must pay, since
they cannot be pre-aggregated (see a4-redis-design.md §5.6).

    python -m experiments.benchmark_metrics_aggregation --sizes 1000 10000 50000
"""

import argparse

from redis.commands.search.query import Query

from experiments import common

MODEL = "bench-model"
VERSION = "bench-v1"
WINDOW_MINUTES = 60


def preaggregated_reader(client, current_minute):
    keys = [
        f"metrics:{VERSION}:{current_minute - i * common.MINUTE_MS}"
        for i in range(WINDOW_MINUTES)
    ]

    def read():
        pipe = client.pipeline()
        for key in keys:
            pipe.hgetall(key)
        buckets = pipe.execute()
        total = sum(int(b.get("total", 0)) for b in buckets)
        errors = sum(int(b.get("errors", 0)) for b in buckets)
        latency_sum = sum(float(b.get("latency_sum_ms", 0)) for b in buckets)
        return total, errors, latency_sum
    return read


def scan_reader(client, start_ms, end_ms, n):
    def read():
        query = (
            Query(f"@version_id:{{{common.escape_tag(VERSION)}}} @timestamp_ms:[{start_ms} {end_ms}]")
            .return_fields("status", "latency_ms")
            .paging(0, n)
            .dialect(2)
        )
        result = client.ft(common.INDEX).search(query)
        total = len(result.docs)
        errors = sum(1 for d in result.docs if d.status == "error")
        latency_sum = sum(float(d.latency_ms) for d in result.docs)
        return total, errors, latency_sum
    return read


def aggregate_reader(client, start_ms, end_ms):
    # FT.AGGREGATE: COUNT and SUM(latency) server-side, over the window.
    args = [
        common.INDEX,
        f"@version_id:{{{common.escape_tag(VERSION)}}} @timestamp_ms:[{start_ms} {end_ms}]",
        "LOAD", "1", "@latency_ms",
        "GROUPBY", "0",
        "REDUCE", "COUNT", "0", "AS", "total",
        "REDUCE", "SUM", "1", "@latency_ms", "AS", "latency_sum",
        "DIALECT", "2",
    ]

    def read():
        return client.execute_command("FT.AGGREGATE", *args)
    return read


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=common.DEFAULT_URL)
    parser.add_argument("--sizes", type=int, nargs="+", default=[1000, 10000, 50000],
                        help="events inside the window")
    parser.add_argument("--reps", type=int, default=200)
    parser.add_argument("--warmup", type=int, default=20)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    client = common.connect(args.url, args.force)
    rows = []

    for n in args.sizes:
        print(f"[metrics-aggregation] N={n}: seeding...", flush=True)
        client.flushdb()
        common.ensure_index(client)
        end = common.now_ms()
        # Spread all n events across the measured window.
        common.seed_events(client, VERSION, MODEL, n, WINDOW_MINUTES, end)
        common.wait_for_index(client, expected_docs=n)

        current_minute = (end // common.MINUTE_MS) * common.MINUTE_MS
        start_ms = current_minute - (WINDOW_MINUTES - 1) * common.MINUTE_MS
        end_ms = current_minute + common.MINUTE_MS - 1

        print(f"[metrics-aggregation] N={n}: measuring...", flush=True)
        preagg = common.summarize(
            common.measure(preaggregated_reader(client, current_minute), args.reps, args.warmup)
        )
        scan = common.summarize(
            common.measure(scan_reader(client, start_ms, end_ms, n), args.reps, args.warmup)
        )
        aggregate = common.summarize(
            common.measure(aggregate_reader(client, start_ms, end_ms), args.reps, args.warmup)
        )

        rows.append({
            "n": n, "preagg": preagg, "scan": scan, "aggregate": aggregate,
        })

    payload = {
        "benchmark": "metrics_aggregation",
        "description": "Additive window metrics: pre-aggregated vs on-demand",
        "window_minutes": WINDOW_MINUTES,
        "env": common.env_info(client, args.reps, args.warmup),
        "rows": rows,
    }
    path = common.save_json("metrics_aggregation", payload)

    table = common.markdown_table(
        ["Events in window", "Pre-agg median (µs)", "Pre-agg p95 (µs)",
         "Scan median (µs)", "Scan p95 (µs)",
         "Aggregate median (µs)", "Aggregate p95 (µs)"],
        [[r["n"], r["preagg"]["median_us"], r["preagg"]["p95_us"],
          r["scan"]["median_us"], r["scan"]["p95_us"],
          r["aggregate"]["median_us"], r["aggregate"]["p95_us"]] for r in rows],
    )
    print("\n" + table)
    print(f"\nSaved {path}")


if __name__ == "__main__":
    main()

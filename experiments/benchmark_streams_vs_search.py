"""Benchmark 1 — Streams vs Redis Search for recent events (Q6).

The latest K events of a version can be read two ways over the same data:

  * Stream  : XREVRANGE walks the per-version Stream backwards (direct tail
              access, full payloads in one call).
  * Search  : FT.SEARCH the index sorted by timestamp, then fetch the matching
              event Hashes (index work plus a second round trip).

We vary N (total events stored for the version) and measure the time to read
the newest K. Hypothesis: the Stream stays roughly constant in N, while the
Search path pays for the index and the extra fetch.

Protocol (shared by all benchmarks, see experiments/common.py): ``--trials``
independent trials per N (fresh data, new seed, shuffled method order); a
trial's value is the median of ``--reps`` calls; results are the median of the
trial medians with a 95% bootstrap CI, and Search vs Stream is compared with
an exact Mann-Whitney U test and the speed ratio. Memory of the Stream, the
event Hashes and the Search index is measured with MEMORY USAGE / FT.INFO.

    python -m experiments.benchmark_streams_vs_search
"""

import argparse
import random

from redis.commands.search.query import Query

from experiments import common

MODEL = "bench-model"
VERSION = "bench-v1"
WINDOW_MINUTES = 60
METHODS = {"stream": "Stream (XREVRANGE)", "search": "Search (FT.SEARCH + HGETALL)"}


def stream_reader(client, cutoff_ms, k):
    def read():
        return client.xrevrange(
            f"events:{VERSION}", min=f"({cutoff_ms}-0", count=k
        )
    return read


def search_reader(client, cutoff_ms, k):
    def read():
        query = (
            Query(f"@version_id:{{{common.escape_tag(VERSION)}}} "
                  f"@timestamp_ms:[{cutoff_ms} +inf]")
            .sort_by("timestamp_ms", asc=False)
            .paging(0, k)
            .no_content()
            .dialect(2)
        )
        result = client.ft(common.INDEX).search(query)
        pipe = client.pipeline()
        for doc in result.docs:
            pipe.hgetall(doc.id)
        return pipe.execute()
    return read


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=common.DEFAULT_URL)
    parser.add_argument("--sizes", type=int, nargs="+", default=[1000, 10000, 50000])
    parser.add_argument("--k", type=int, default=10, help="events to return")
    parser.add_argument("--trials", type=int, default=10)
    parser.add_argument("--reps", type=int, default=100, help="timed calls per trial")
    parser.add_argument("--warmup", type=int, default=10)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    client = common.connect(args.url, args.force)
    rng = random.Random(2026)   # method order and bootstrap resampling
    rows = []

    for n in args.sizes:
        trials = {m: [] for m in METHODS}
        memory = None
        for t in range(args.trials):
            print(f"[streams-vs-search] N={n} trial {t + 1}/{args.trials}", flush=True)
            client.flushdb()
            common.ensure_index(client)
            end = common.now_ms()
            common.seed_events(client, VERSION, MODEL, n, WINDOW_MINUTES, end,
                               seed=1000 * n + t)
            common.wait_for_index(client, expected_docs=n)
            cutoff = end - 86_400_000   # the app's 24-hour raw retention

            if t == 0:
                memory = {
                    "stream_bytes": client.memory_usage(f"events:{VERSION}", samples=0) or 0,
                    "event_hashes_bytes": common.memory_of(client, "event:*")[0],
                    "search_index_bytes": common.index_memory_bytes(client),
                }

            result = common.measure_trial(
                {"stream": stream_reader(client, cutoff, args.k),
                 "search": search_reader(client, cutoff, args.k)},
                args.reps, args.warmup, rng,
            )
            for m, value in result.items():
                trials[m].append(value)

        rows.append({
            "n": n,
            "summary": {m: common.summarize_trials(v, rng) for m, v in trials.items()},
            "search_vs_stream": common.compare(trials["search"], trials["stream"], rng),
            "memory": memory,
        })

    payload = {
        "benchmark": "streams_vs_search",
        "description": f"Read the newest K={args.k} events: Stream vs Search",
        "k": args.k,
        "protocol": common.protocol_info(args),
        "env": common.env_info(client, args.reps, args.warmup),
        "rows": rows,
    }
    path = common.save_json("streams_vs_search", payload)

    print(f"\nRead newest {args.k} events — ms, median of {args.trials} trial medians [95% CI]\n")
    print(common.markdown_table(
        ["N events"] + list(METHODS.values()),
        [[r["n"]] + [common.fmt_ci(r["summary"][m], 1000, 3) for m in METHODS]
         for r in rows],
    ))
    print("\nSearch vs Stream\n")
    print(common.markdown_table(
        ["N events", "Ratio Search/Stream [95% CI]", "Mann-Whitney U", "p-value"],
        [[r["n"]] + common.fmt_compare(r["search_vs_stream"]) for r in rows],
    ))
    print("\nMemory (KB)\n")
    print(common.markdown_table(
        ["N events", "Stream", "Event Hashes", "Search index"],
        [[r["n"], r["memory"]["stream_bytes"] // 1024,
          r["memory"]["event_hashes_bytes"] // 1024,
          r["memory"]["search_index_bytes"] // 1024] for r in rows],
    ))
    print(f"\nSaved {path}")


if __name__ == "__main__":
    main()

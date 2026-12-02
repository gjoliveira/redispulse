"""Benchmark 1 — Streams vs Redis Search for recent events (Q6).

The latest K events of a version can be read two ways over the same data:

  * Stream  : XREVRANGE walks the per-version Stream backwards (direct tail
              access, full payloads in one call).
  * Search  : FT.SEARCH the index sorted by timestamp, then fetch the matching
              event Hashes (index work plus a second round trip).

We vary N (total events stored for the version) and measure the time to read
the newest K. Hypothesis: the Stream stays roughly constant in N, while the
Search path pays for the index and the extra fetch.

    python -m experiments.benchmark_streams_vs_search --sizes 1000 10000 50000
"""

import argparse

from redis.commands.search.query import Query

from experiments import common

MODEL = "bench-model"
VERSION = "bench-v1"
WINDOW_MINUTES = 60


def _vtag():
    return common.escape_tag(VERSION)


def stream_reader(client, cutoff_ms, k):
    def read():
        return client.xrevrange(
            f"events:{VERSION}", min=f"({cutoff_ms}-0", count=k
        )
    return read


def search_reader(client, cutoff_ms, k):
    def read():
        query = (
            Query(f"@version_id:{{{_vtag()}}} @timestamp_ms:[{cutoff_ms} +inf]")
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
    parser.add_argument("--reps", type=int, default=200)
    parser.add_argument("--warmup", type=int, default=20)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    client = common.connect(args.url, args.force)
    rows = []

    for n in args.sizes:
        print(f"[streams-vs-search] N={n}: seeding...", flush=True)
        client.flushdb()
        common.ensure_index(client)
        end = common.now_ms()
        common.seed_events(client, VERSION, MODEL, n, WINDOW_MINUTES, end)
        common.wait_for_index(client, expected_docs=n)

        cutoff = end - 86_400_000  # 24h window, like get_latest_events

        print(f"[streams-vs-search] N={n}: measuring...", flush=True)
        stream = common.summarize(
            common.measure(stream_reader(client, cutoff, args.k), args.reps, args.warmup)
        )
        search = common.summarize(
            common.measure(search_reader(client, cutoff, args.k), args.reps, args.warmup)
        )

        stream_bytes = client.memory_usage(f"events:{VERSION}") or 0
        index_mb = float(client.ft(common.INDEX).info().get("inverted_sz_mb", 0))

        rows.append({
            "n": n,
            "stream": stream,
            "search": search,
            "stream_kib": round(stream_bytes / 1024, 1),
            "index_inverted_mb": round(index_mb, 3),
        })

    payload = {
        "benchmark": "streams_vs_search",
        "description": "Read the latest K events of a version: Stream vs Search",
        "k": args.k,
        "env": common.env_info(client, args.reps, args.warmup),
        "rows": rows,
    }
    path = common.save_json("streams_vs_search", payload)

    table = common.markdown_table(
        ["N events", "Stream median (µs)", "Stream p95 (µs)",
         "Search median (µs)", "Search p95 (µs)", "Stream (KiB)", "Index inv. (MB)"],
        [[r["n"], r["stream"]["median_us"], r["stream"]["p95_us"],
          r["search"]["median_us"], r["search"]["p95_us"],
          r["stream_kib"], r["index_inverted_mb"]] for r in rows],
    )
    print("\n" + table)
    print(f"\nSaved {path}")


if __name__ == "__main__":
    main()

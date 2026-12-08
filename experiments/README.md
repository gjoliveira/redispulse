# Experiments

Small, reproducible benchmarks that turn the project's design
**claims** into **measurements**. Each targets a trade-off analysed in
`docs/m2/a4-redis-design.md`:

| Benchmark | Trade-off | Design decision |
|---|---|---|
| `benchmark_streams_vs_search.py` | Reading recent events: Stream vs Search | E2 (indexing), Q6 |
| `benchmark_metrics_aggregation.py` | Window metrics read: pre-aggregated vs on-demand | E3 (metrics), Q9, §5.6 |
| `benchmark_ingestion.py` | Write cost of maintaining the aggregates | E3 (metrics), Q4 |
| `benchmark_redis_metrics.py` | All metrics in Redis: `FT.AGGREGATE` vs t-digest + Redis Function | E3 (metrics), Q9, §5.6 |

Written results and conclusions are in [RESULTS.md](RESULTS.md); raw numbers
land in `results/*.json`.

## Prerequisites

- The isolated test Redis (the benchmarks **flush** their database, so they
  refuse to run against the dev Redis on 6379):

  ```bash
  docker compose -f compose.test.yaml up -d
  ```

- A Python environment with the project requirements installed.

## Run

```bash
python -m experiments.benchmark_streams_vs_search --sizes 1000 10000 50000
python -m experiments.benchmark_metrics_aggregation --sizes 1000 10000 50000
python -m experiments.benchmark_ingestion --base 10000 --reps 500
python -m experiments.benchmark_redis_metrics --sizes 1000 10000 50000
```

Each prints a Markdown table and writes `results/<name>.json`.

Useful flags: `--reps` (timed repetitions, default 200), `--warmup`
(discarded first runs, default 20), `--sizes` (event counts), `--url`
(default `redis://localhost:6380/0`), `--force` (allow a non-test Redis).

## Methodology

- **Isolation.** A dedicated, ephemeral Redis (port 6380); each size is run on
  a freshly `FLUSHDB`-ed database.
- **Warm-up.** The first `--warmup` calls are discarded (first access is
  always slower).
- **Repetition.** `--reps` timed calls per method; we report the **median**
  and **p95**, not the mean, so a stray outlier does not dominate.
- **What is timed.** Only the read path of interest — seeding and indexing
  happen before timing. The benchmarks wait for Redis Search to finish
  indexing before measuring.
- **Faithfulness.** The measured commands are the ones the application uses
  (e.g. the pre-aggregated reader sums the same minute buckets as
  `get_metrics`; the search reader mirrors `filter_events`).

## Caveats

These are **illustrative, single-machine** numbers (synthetic data, local
Redis, persistence off), not absolute performance guarantees. The value is in
the **shape** of each curve — flat vs growing — and whether it confirms the
design hypothesis, not in the exact microseconds, which vary by machine and
run. The environment of each run is recorded in the result JSON.

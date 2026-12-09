# Experiments

Small, reproducible benchmarks that turn the project's design **claims** into
**measurements**. Each answers one design question analysed in
`docs/m2/a4-redis-design.md`:

| Benchmark | Design question | Design decision |
|---|---|---|
| `benchmark_streams_vs_search.py` | Reading the latest events: Stream vs Search | E2 (indexing), Q6 |
| `benchmark_metrics.py` | Monitoring metrics: computed on demand (`FT.AGGREGATE`) vs pre-aggregated (counters + t-digest + Redis Function) — reads, writes, percentile accuracy, memory | E3 (metrics), Q4, Q9, §5.6 |

| File | Role |
|---|---|
| [RESULTS.md](RESULTS.md) | The written report: protocol, tables, figures, conclusions |
| [analysis.ipynb](analysis.ipynb) | Reads `results/*.json`, draws the figures into `figures/` (never runs a benchmark) |
| `results/*.json` | Raw numbers of the last run, including every trial |
| `common.py` | Shared harness: connection guard, seeding, timing, statistics |

## Prerequisites

- The isolated test Redis (the benchmarks **flush** their database, so they
  refuse to run against the dev Redis on 6379):

  ```bash
  docker compose -f compose.test.yaml up -d
  ```

- A Python environment with the project requirements installed. The notebook
  additionally needs `pip install matplotlib jupyter`.

## Run

```bash
python -m experiments.benchmark_streams_vs_search
python -m experiments.benchmark_metrics
```

Each prints Markdown tables and writes `results/<name>.json`. Then open
`analysis.ipynb` and *Run All* (or `jupyter nbconvert --to notebook --execute
--inplace experiments/analysis.ipynb`) to refresh the figures.

Useful flags: `--trials` (independent trials, default 10), `--reps` (timed
calls per trial), `--warmup` (discarded first calls), `--sizes` (event
counts), `--url` (default `redis://localhost:6380/0`), `--force` (allow a
non-test Redis). `benchmark_metrics.py` also takes `--write-bases`,
`--write-reps`, `--acc-sizes` and `--acc-seeds`.

## Methodology

- **Isolation.** A dedicated, ephemeral Redis (port 6380); every trial starts
  from a freshly `FLUSHDB`-ed database.
- **Independent trials.** Each configuration is run in `--trials` trials, each
  with newly seeded data (a different random seed). A trial contributes **one
  value: the median of its `--reps` timed calls**, after `--warmup` discarded
  calls (first access is always slower).
- **Shuffled order.** Inside each trial the methods are timed in a random
  order, so drift (caches, CPU frequency) does not always favour the same one.
- **Confidence intervals.** We report the **median of the trial medians with a
  95% percentile-bootstrap confidence interval** (10 000 resamples).
- **Significance and effect size.** Methods are compared with an **exact
  two-sided Mann-Whitney U test** on the trial medians (no normality
  assumption; with 10 vs 10 trials the smallest attainable p-value is
  1.1 × 10⁻⁵, i.e. complete separation), and the **ratio of medians** with its
  bootstrap CI.
- **Accuracy.** Percentile estimates are compared with the exact values over
  many seeds and three latency distributions (mean and worst error).
- **Memory.** `MEMORY USAGE` (exact, `SAMPLES 0`) per structure, and the
  Search index size from `FT.INFO`.
- **What is timed.** Only the operation of interest — seeding and indexing
  happen before timing; the benchmarks wait for Redis Search to finish
  indexing.
- **Faithfulness.** The measured commands are the ones the application uses:
  option C is timed through the real `RedisEventStore.get_metrics`, the real
  `ingest_event` is timed as a write path, the Stream reader uses the same
  `XREVRANGE` as `get_latest_events`, and the Search reader queries the index
  the way `filter_events` does.

## Caveats

These are **illustrative, single-machine** numbers (synthetic data, local
Redis, persistence off), not absolute performance guarantees. The value is in
the **shape** of each curve — flat vs growing — and in whether the difference
is significant, not in the exact microseconds, which vary by machine. The
environment and protocol of each run are recorded in the result JSON.

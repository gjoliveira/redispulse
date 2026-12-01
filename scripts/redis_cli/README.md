# Native Redis queries (Q1–Q11)

Reproducible `redis-cli` scripts that implement the application's eleven
queries using **native Redis commands**, independently of the Python API.
They show, in Redis' own language, how each query maps to Hashes, Sets,
Streams, Redis Search, transactions, and expiration.

Each script prints every command as `redis-cli ...` before running it, so the
output is a readable transcript for the report and the demo.

## Prerequisites

- A running Redis 8 with the Search module. The project's Docker Redis
  provides this:

  ```bash
  docker compose up -d
  ```

- A way to reach it. The scripts pick one automatically:
  1. `redis-cli` on your PATH (connects to `redis://127.0.0.1:6379`), or
  2. otherwise `docker compose exec -T redis redis-cli`.

  Override either with environment variables, e.g.:

  ```bash
  REDIS_URL=redis://127.0.0.1:6379 bash scripts/redis_cli/run_all.sh
  REDIS_CLI="docker compose exec -T redis redis-cli" bash scripts/redis_cli/run_all.sh
  ```

## Run

Everything, in order (seed + Q1–Q11):

```bash
bash scripts/redis_cli/run_all.sh
```

Or one group at a time (each is independent, but run the seed first):

```bash
bash scripts/redis_cli/00_seed.sh        # fixed demo dataset
bash scripts/redis_cli/10_registry.sh    # Q1–Q3
bash scripts/redis_cli/20_events.sh      # Q4–Q6
bash scripts/redis_cli/30_search.sh      # Q7–Q8
bash scripts/redis_cli/40_metrics.sh     # Q9–Q10
bash scripts/redis_cli/50_retention.sh   # Q11
```

## Reproducibility and safety

- All demo keys use the `cli-demo` / `cli-v1` / `cli-v2` identifiers, so the
  scripts **never touch the application's own data** (`llm-*`, `conv-*`,
  `code-*`) and are safe against the development Redis.
- `00_seed.sh` first deletes any previous `cli-*` keys, then recreates a fixed
  dataset (1 model, 2 versions, 18 events with chosen latencies and a few
  errors). Event timestamps are relative to now, so they always fall inside
  the 24-hour ingestion window.
- Because every query is scoped to the demo versions, the output is the same
  on every run, regardless of what else is stored in Redis.

## Query map

| Script | Queries | Main Redis features |
|---|---|---|
| `10_registry.sh` | Q1–Q3 | Hashes, Sets, safe-delete checks |
| `20_events.sh` | Q4–Q6 | `MULTI`/`EXEC`, Streams (`XADD`/`XREVRANGE`) |
| `30_search.sh` | Q7–Q8 | `FT.SEARCH`, projection (`RETURN`/`NOCONTENT`) |
| `40_metrics.sh` | Q9–Q10 | metric Hashes + `FT.AGGREGATE … REDUCE QUANTILE` |
| `50_retention.sh` | Q11 | `TTL`, `EXPIRE`/`EXPIREAT`, `XTRIM` |

## Fidelity to the application

The scripts issue the same Redis commands the Python code issues, so they
double as an executable reference for the implementation:

- Q4 shows the `WATCH` + `EXISTS` optimistic-lock checks and the full
  `MULTI`/`EXEC` transaction (including `XTRIM`), as in
  `RedisEventStore.ingest_event`. A flat script cannot branch or retry on a
  watched-key change the way the app does; run via `run_all.sh` for a clean
  state.
- Q6 excludes entries older than 24h with the exclusive Stream min ID, like
  the app.
- Q9/Q10 percentiles use the **same `FT.SEARCH … RETURN latency_ms`** the app
  runs; the app then sorts and computes exact p50/p95/p99 in Python (R-7).
  The scripts also show `FT.AGGREGATE … REDUCE QUANTILE` as a clearly labelled
  server-side alternative (approximate; option B in
  `docs/m2/a4-redis-design.md` §5.6) that the app does **not** use.

As with the additive metrics, any arithmetic (summing buckets, interpolating
percentiles) happens in the application, not in Redis; the scripts show the
Redis commands and explain the derivation in comments.

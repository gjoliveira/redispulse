# Native Redis queries (Q1–Q11)

Reproducible `redis-cli` demonstrations of the eleven RedisPulse application
queries, independently of the Python API. They illustrate Hashes, Sets,
Streams, Redis Search, transactions, Redis Functions, t-digests and expiration.

The scripts print the main Redis commands and their results, providing a
readable transcript for the report and presentation. They are educational
demonstrations, not a replacement for the application's validation and
concurrency controls.

## Prerequisites

- Redis 8 with Redis Search, t-digest and Redis Functions support. Use the
  project's Docker configuration:

  ```bash
  docker compose up -d
  ```

- The scripts automatically use `redis-cli` on your PATH (default connection:
  `redis://127.0.0.1:6379`), or fall back to `docker compose exec -T redis redis-cli`.

  Override the connection if necessary:

  ```bash
  REDIS_URL=redis://127.0.0.1:6379 bash scripts/redis_cli/run_all.sh
  REDIS_CLI="docker compose exec -T redis redis-cli" bash scripts/redis_cli/run_all.sh
  ```

## Run

From the repository root, execute the complete demonstration (seed + Q1–Q11):

```bash
bash scripts/redis_cli/run_all.sh
```

Alternatively, run individual groups after initializing the demo dataset:

```bash
bash scripts/redis_cli/00_seed.sh        # reset and seed demo data
bash scripts/redis_cli/10_registry.sh    # Q1–Q3
bash scripts/redis_cli/20_events.sh      # Q4–Q6
bash scripts/redis_cli/30_search.sh      # Q7–Q8
bash scripts/redis_cli/40_metrics.sh     # Q9–Q10
bash scripts/redis_cli/50_retention.sh   # Q11
```

Run the seed again before repeating `20_events.sh`, otherwise its fixed
request ID is rejected as a duplicate. Run search and metrics shortly after
seeding so that the events remain within the 60-minute demonstration windows.

## Reproducibility and safety

- The seed resets demo keys matching the reserved `cli-*` identifiers and
  creates one model (`cli-demo`), two versions (`cli-v1`, `cli-v2`) and
  18 synthetic events (10 and 8 respectively).
- The seed initializes the Search index if absent and loads/replaces the
  shared `redispulse` Redis Function library. It does not validate an existing
  index's schema.
- The scripts are intended for a controlled development Redis instance.
  They share the global model registry, Search index and function library
  with the application. Do not use the reserved demo identifiers for real
  data or run the demo concurrently with another demo.
- The seed uses relative event timestamps and synthetic registration times.
  Repeated runs reproduce the aggregate results, not necessarily timestamps,
  TTLs, Stream IDs, bucket boundaries or global registry listings.
- `run_all.sh` stops if a child script returns a non-zero exit status.
  Individual scripts do not propagate every possible Redis command error;
  successful completion alone is not a comprehensive correctness check.

## Query map

| Script | Queries | Main Redis features |
|---|---|---|
| `10_registry.sh` | Q1–Q3 | Hashes, Sets, `MULTI/EXEC`, usage markers |
| `20_events.sh` | Q4–Q6 | `WATCH`, `MULTI/EXEC`, Hashes, Streams, `FCALL record_latency` |
| `30_search.sh` | Q7–Q8 | `FT.SEARCH`, TAG/numeric/text filters, `RETURN`, `NOCONTENT` |
| `40_metrics.sh` | Q9–Q10 | Metric Hashes, t-digests, `FCALL window_metrics` |
| `50_retention.sh` | Q11 | `TTL`, `EXPIRE`/`EXPIREAT` policies, `XTRIM MINID` |

## Query-specific limitations

The scripts demonstrate the current data model and principal access patterns,
but deliberately simplify application-level behavior.

| Query | Demonstration | Limitations |
|---|---|---|
| Q1 — Create/retrieve model | `HSET`, `SADD`, `HGETALL`, `SMEMBERS` | Uses a fixed scratch ID and direct writes. Does not reproduce schema validation, duplicate registration rejection or atomic registry creation under concurrency. The global model listing may include non-demo models. |
| Q2 — Create/list versions | Version Hashes and model-version Sets, including `context_window` and generated registration timestamps. | Assumes a valid active parent and unused version IDs. Does not reproduce all parent/status, uniqueness, timestamp or schema checks, or concurrent registration safeguards. |
| Q3 — Update/archive/delete | Updates editable metadata, archives one version, cascades model archival with `MULTI/EXEC`, and checks usage markers and version membership before deleting scratch records. | Uses known scratch versions rather than dynamically discovering and watching the complete membership. Checks and deletion writes are not protected by the application's optimistic-locking and retry logic. Demonstrates deletion restrictions through checks, not rejected API deletion requests. |
| Q4 — Ingest event | Checks duplicate IDs and active model/version metadata; writes the event Hash, Stream, usage markers, counters and t-digest in one `MULTI/EXEC` transaction. | Uses one fixed successful event. Does not reproduce all schema, event-age, future-clock-skew or registration-time checks, or demonstrate error-event ingestion in this transaction. Validation occurs before `WATCH` on separate connections; there is no retry or explicit detection of a null `EXEC` result. Redis transactions do not roll back runtime command errors. Not concurrency-safe equivalent to the application. |
| Q5 — Retrieve event | Direct `HGETALL` for an existing and a missing request ID. | Missing keys return an empty result rather than an HTTP 404. No API response serialization or schema validation is demonstrated. |
| Q6 — Latest K events | `XREVRANGE` with an exclusive lower Stream-ID bound and `COUNT 3`. | Fixed version and K; does not demonstrate the application's parameter validation or K cap. Ordering and retention are based on Stream IDs (ingestion order), not the event's `timestamp_ms` field. |
| Q7 — Filter events | Combines version, time, error status and minimum latency; demonstrates full results, `NOCONTENT` and field projection. | Uses fixed filters, a 60-minute range and a fixed result limit. Does not reproduce dynamic query construction, arbitrary input escaping, field allow-list validation or API response formatting. `NOCONTENT` is an additional native Redis demonstration. |
| Q8 — Search error messages | Full-text search for `timeout`, scoped to demo versions and a time range. | Uses a fixed keyword and filters; does not demonstrate arbitrary keyword escaping or input validation. The two-version search is an additional native Redis example; the application endpoint is scoped to one version. |
| Q9 — Version metrics | Inspects buckets and calls the same `window_metrics` Redis Function used by the application. | Uses a fixed 60-minute window and known version. Empty windows, unknown versions and other supported window sizes are not demonstrated. Percentiles are approximate. Bucket inspection adds extra calls and is not part of the normal application access pattern or a performance benchmark. |
| Q10 — Compare versions | Calls `window_metrics` for both versions using the same minute boundaries. | Uses fixed version IDs and sequential calls, not an atomic cross-version snapshot. Concurrent ingestion could change results between calls. Does not demonstrate invalid version/window handling or API response formatting. |
| Q11 — Retention | Inspects TTLs, trims the demo version Stream and demonstrates actual removal using an isolated temporary Stream. | Verifies configured TTLs, not actual Hash or t-digest expiration after 24 hours or seven days. The temporary Stream uses artificial IDs. Does not demonstrate continuous retention enforcement or change the application's temporal semantics. |

## Metrics implementation (Q9–Q10)

The current application uses server-side aggregation (option C), rather than
retrieving raw latencies through Redis Search for client-side percentile
calculation.

- Per-minute `metrics:<version_id>:<minute_ms>` Hashes store request counts,
  error counts and latency sums.
- Per-minute `latency:<version_id>:<minute_ms>` t-digests store approximate
  latency distributions. Ingestion updates them with `FCALL record_latency`.
- `FCALL window_metrics` sums the counters, calculates error rate, throughput
  and average latency, merges existing t-digests with `TDIGEST.MERGE`,
  estimates p50/p95/p99 with `TDIGEST.QUANTILE`, and deletes the temporary
  `latency-merge:<version_id>` key after successful computation.

For a window of `n` minutes, the function receives `2n + 2` keys, in order:
the version Hash, `n` metric Hashes, `n` t-digests and the temporary merged
digest. Its two remaining arguments are the window size in minutes and seconds.
The 60-minute demonstration therefore passes 122 keys and arguments `60 3600`.

The window includes the current minute bucket and the preceding `n - 1`
buckets; throughput uses the full configured window duration in seconds.
The previous exact Python percentile approach and `FT.AGGREGATE ... REDUCE
QUANTILE` alternative belong to the benchmark comparison, not the current
production query path.

## Retention policies (Q11)

| Structure | Retention |
|---|---|
| Event Hash | 24 hours from ingestion (`EXPIRE`) |
| Stream entries | 24-hour Stream-ID cutoff when `XTRIM MINID` runs; no key TTL |
| Metric Hash | 7 days after the end of its minute bucket (`EXPIREAT`) |
| Latency t-digest | 24 hours after the end of its minute bucket (`EXPIREAT`) |
| Request/model/version usage markers | No expiration |
| Temporary merged t-digest | Deleted after successful metric computation |

Stream trimming is explicit, not automatic expiration. Event Hash and Stream
retention are ingestion-based, whereas aggregate expiration is bucket-based.
These policies are not identical event-time retention guarantees.

## Validation

All query groups were manually validated individually and through two complete
`run_all.sh` executions. The integrated run adds one successful event with
275.5 ms latency to `cli-v1`. The resulting metrics matched the REST API.

Expected results shortly after a complete run:

| Metric | cli-v1 | cli-v2 |
|---|---:|---:|
| Request count | 11 | 8 |
| Error count | 2 | 1 |
| Error rate | 18.18% | 12.5% |
| Average latency (ms) | 330.5 | 192.5 |
| Throughput (requests/s) | 0.003056 | 0.002222 |
| p50 (ms, approximate) | 200 | 150 |
| p95 (ms, approximate) | 1100 | 600 |
| p99 (ms, approximate) | 1100 | 600 |

After the seed alone, `cli-v1` has 10 requests, 2 errors and an average
latency of 336 ms. `cli-v2` is unchanged.

With the API running, verify the integrated results:

```bash
curl -s "http://localhost:8001/compare?version_a=cli-v1&version_b=cli-v2&window=60" \
    | python -m json.tool
```

Check that no temporary merged t-digests or retention demo Stream remain:

```bash
docker compose exec -T redis redis-cli --scan --pattern 'latency-merge:cli-*'
docker compose exec -T redis redis-cli EXISTS events:cli-retention-demo
```

Expected: no matching digest keys and `0`, respectively.

Manual validation also confirmed duplicate-event rejection, preservation of
recent Stream entries and removal of an artificially old entry. These tests
do not establish full application equivalence, concurrent correctness,
long-term expiration or percentile accuracy at scale. The runner's normal
execution was validated; its failure-interruption path was not deliberately
triggered.

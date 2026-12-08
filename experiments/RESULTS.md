# Benchmark results

Measurements for the design trade-offs described in
[README.md](README.md). See there for how to reproduce them.

**These are illustrative single-machine numbers, not absolute performance
results.** What matters is the *shape* of each curve and whether it confirms
the design hypothesis.

**Environment (this run).** Redis 8.12.0, Python 3.13.18,
macOS (arm64), 200 timed repetitions after 20 warm-up calls, isolated test
Redis on port 6380. Captured 2026-12-02; see `results/*.json` for the raw data.

---

## Experiment 1 — Streams vs Search for recent events (Q6)

Read the newest K = 10 events of a version, as N (total stored events) grows.
`Stream` uses `XREVRANGE`; `Search` uses `FT.SEARCH` sorted by time plus a
pipelined fetch of the matching Hashes.

| N events | Stream median (µs) | Stream p95 (µs) | Search median (µs) | Search p95 (µs) | Stream mem (KiB) | Index inverted (MB) |
|---|---|---|---|---|---|---|
| 1 000 | 591 | 842 | 1 374 | 2 181 | 98 | 0.027 |
| 10 000 | 580 | 1 028 | 2 788 | 3 257 | 914 | 0.256 |
| 50 000 | 566 | 905 | 9 796 | 11 595 | 4 618 | 1.279 |

**Reading.** The Stream is **flat at ~0.58 ms** regardless of N: `XREVRANGE`
jumps to the tail and returns K entries directly. The Search path **grows with
N** (1.4 ms → 9.8 ms, ~7×), because it sorts through the index and then makes a
second round trip to load the Hashes.

**Conclusion.** For "most recent K events", the Stream is the right structure —
constant time and a single round trip. This confirms the design's choice of a
per-version Stream for Q6, with Search reserved for the attribute filtering
(Q7/Q8) it is actually needed for. The index is cheap in memory (~1.3 MB for
50k events), so keeping both is a reasonable space cost for the two distinct
access patterns.

---

## Experiment 2 — Pre-aggregated vs on-demand metrics (Q9)

Compute the additive window metrics (count, errors, latency sum) over a fixed
60-minute window as the number of events *inside the window* grows.
`Pre-agg` sums the per-minute metric Hashes; `Scan` reads the window's events
via `FT.SEARCH` and sums them in the client; `Aggregate` reduces them
server-side with `FT.AGGREGATE`.

| Events in window | Pre-agg median (µs) | Pre-agg p95 (µs) | Scan median (µs) | Scan p95 (µs) | Aggregate median (µs) | Aggregate p95 (µs) |
|---|---|---|---|---|---|---|
| 1 000 | 895 | 1 105 | 10 030 | 11 868 | 950 | 1 244 |
| 10 000 | 976 | 1 151 | 93 294 | 100 136 | 5 655 | 6 436 |
| 50 000 | 986 | 1 229 | 492 223 | 534 015 | 26 590 | 29 706 |

**Reading.**

- **Pre-aggregated is flat at ~1 ms** — it always reads 60 minute buckets,
  whatever the event volume. This is the whole point of maintained aggregates.
- **On-demand scan grows linearly** and becomes very expensive: ~10 ms at 1k,
  but **~0.5 s at 50k** events in the window (pulling every event's fields to
  the client to sum them).
- **Server-side aggregate also grows** (it still visits every matching event)
  but is **~18× cheaper than the client scan** at 50k, because it does the
  reduction inside Redis and ships only the result.

**Conclusion.** For the standard additive metrics, maintained per-minute
aggregates are decisively better — flat and sub-millisecond — which validates
the E3 design decision.

This also **quantifies the §5.6 percentile argument.** Percentiles cannot be
pre-aggregated, so they must take an on-demand path over the window's events.
At the project's assumed scale (a window holding ~thousands of events) the
app's exact percentile `FT.SEARCH` costs on the order of ~10 ms — acceptable.
But the scan curve shows that if a window held ~50k events this would reach
hundreds of milliseconds, which is exactly when the server-side
`FT.AGGREGATE … QUANTILE` (option B) or a pre-aggregated sketch (t-digest,
option C) becomes worth its extra cost. The measurements put a number on "the
window is small enough".

---

## Experiment 3 — The write cost of maintaining the aggregates (Q4)

Experiment 2 shows pre-aggregated metrics are far cheaper to *read*. This is
the other half of that trade-off: what they cost *on every write*. We time
three write paths for one event, against an up-to-date index (so each also
pays Search indexing), with 10 000 events pre-loaded.

| Write path | Median (µs) | p95 (µs) | Mean (µs) |
|---|---|---|---|
| event-only (HSET + XADD) | 519 | 1 228 | 624 |
| with-metrics (+ bucket counters) | 557 | 944 | 676 |
| full `ingest_event` (WATCH + MULTI/EXEC + markers + metrics) | 2 926 | 4 633 | 3 158 |

**Reading.**

- Maintaining the per-minute buckets adds only **~38 µs per event**
  (with-metrics minus event-only) — a few cheap `HINCRBY`/`HINCRBYFLOAT`/
  `EXPIREAT` ops folded into a round trip that already happens. It is small
  enough to sit near the measurement noise.
- The **full ingestion path costs ~2.9 ms**, roughly 5× the bare write — but
  that cost is dominated by the `WATCH` + validation reads + `MULTI/EXEC`
  transaction and the usage markers, **not** by the metric counters.

**Flat in stored volume.** Running the same benchmark with different amounts of
data already stored confirms the per-event write cost does not grow with N
(unlike the on-demand *read* scan, which does):

| Pre-loaded events | event-only (µs) | with-metrics (µs) | full `ingest_event` (µs) |
|---|---|---|---|
| 1 000 | 451 | 479 | 2 834 |
| 10 000 | 455 | 483 | 2 913 |
| 50 000 | 492 | 536 | 3 063 |

From 1k to 50k stored events (50×), the cost barely moves (~10%, consistent
with slightly heavier index maintenance), confirming ingestion is ≈O(1) in N.

**Conclusion.** Pre-aggregation buys the flat ~1 ms reads of Experiment 2 for
only ~38 µs of extra write work per event — an overwhelmingly good trade at any
scale this project targets. The real per-event ingestion cost lives in the
transactional consistency machinery, which is a deliberate correctness choice,
not in maintaining the aggregates.

---

## Experiment 4 — Computing *all* window metrics inside Redis (Q9, §5.6)

Experiments 2 and 3 settle the additive metrics, but in the application the
last step still ran in Python: summing the minute buckets, the ratios, and
(the costly part) exact percentiles from `FT.SEARCH` + sort. Here we compare
two ways to have **Redis compute the full metric set** — request and error
counts, error rate, average latency, throughput, p50/p95/p99 — against that
baseline. Option letters follow `a4-redis-design.md` §5.6.

- **B — on demand:** one `FT.AGGREGATE` over the window's raw events
  (`COUNT`, `SUM` of an `is_error` flag, `AVG`, three `QUANTILE` reducers,
  `APPLY` for the rates). Nothing extra is maintained on write.
- **C — pre-aggregated:** the per-minute counter Hashes plus a per-minute
  **t-digest** of latencies, combined by a **Redis Function** that sums the
  buckets and merges the digests (`TDIGEST.MERGE` + `TDIGEST.QUANTILE`).
- **A — baseline:** the previous application path (bucket sums in Python,
  exact percentiles from `FT.SEARCH` sorted in Python).

60-minute window; latencies follow the simulator's shape (right-skewed
generations, ~3% fast rejections, tail clipped at the 5 s timeout).

**Reads — full metric set (median µs)**

| Events in window | B: `FT.AGGREGATE` | C: t-digest + Function | A: baseline |
|---|---|---|---|
| 1 000 | 1 613 | 729 | 13 659 |
| 10 000 | 11 479 | 905 | 124 097 |
| 50 000 | 56 172 | 886 | 639 398 |

**Writes — per event, 10 000 events pre-loaded (median µs)**

| Write path | Median | p95 |
|---|---|---|
| event only (all B needs) | 450 | 541 |
| + counters (A) | 495 | 601 |
| + counters + t-digest (C) | 494 | 551 |

**Accuracy — relative error vs the exact value (%)**

| Events | B p50 | B p95 | B p99 | C p50 | C p95 | C p99 |
|---|---|---|---|---|---|---|
| 1 000 | 0.46 | 4.12 | **52.4** | 0.16 | 0.22 | 0.61 |
| 10 000 | 0.00 | 1.31 | 7.6 | 0.96 | 0.38 | 0.89 |
| 50 000 | 0.14 | 2.59 | 1.9 | 0.94 | 0.21 | 0.14 |

Counts, error counts and average latency are exact for both options.

**Reading.**

- **C is flat at ~0.9 ms** — like Experiment 2, its cost depends on the
  number of minutes, not events. **B grows linearly** (63× slower than C at
  50k) because it still visits every event; the baseline is ~700× slower.
- **The t-digest costs nothing measurable on write**: C's median equals the
  counters-only path (the `FCALL` rides in the same transaction round trip).
- **B's percentiles are unreliable in the tail.** `REDUCE QUANTILE` is a
  coarse internal estimate: at 1 000 events it reported p99 = 5 000 ms for a
  true 3 285 ms (even on the integers 1–1000 it returns p99 = 981, not 990).
  C stays within ~1% everywhere.
- **Memory is C's price.** A t-digest takes ~10 KB whatever it holds (a
  counter Hash: ~70 bytes). Digests are therefore kept 24 hours — the horizon
  percentiles already had when they came from raw events — not 7 days:
  at most 4 versions × 1 440 minutes × 10 KB ≈ 57 MB.
- **Small samples.** With only a few values in the window the digest returns
  sample values rather than interpolating (p50 of [100, 200, 300, 1400] is
  300, where exact R-7 gives 250); the difference vanishes as volume grows.

**Conclusion.** Option **C** is adopted: every metric is now computed by
Redis (`get_metrics` is a single `FCALL window_metrics`), reads are flat and
sub-millisecond, writes cost the same as before, and percentiles stay within
~1%. This trades §5.6's original *exactness* requirement for bounded,
volume-independent cost — the scale argument §5.6 anticipated for option C.

---

## Summary

| Trade-off | Winner at the project's scale | Why |
|---|---|---|
| Recent events (Q6) | **Stream** | Constant time, one round trip; Search grows with N |
| Additive metrics — read (Q9) | **Pre-aggregated buckets** | Flat ~1 ms vs an on-demand scan that grows with events |
| Additive metrics — write (Q4) | **Pre-aggregated buckets** | Maintaining them costs only ~38 µs/event |
| Distribution metrics (percentiles) | **t-digest per minute (option C)**, merged by a Redis Function | Flat ~0.9 ms, ~1% error, no measurable write cost; B is slower and imprecise in the tail |

Measuring both sides closes the metrics trade-off: pre-aggregation pays a tiny,
constant write cost to keep reads flat and cheap. The results confirm the
design hypotheses and, just as importantly, show *where* each choice would stop
being the right one.

#!/usr/bin/env bash
#
# Q9-Q10 — monitoring metrics and version comparison.
#
# This is the most instructive group, because the two metric families are
# served by two different structures:
#
#   * Additive metrics (request count, error count, latency sum -> error rate,
#     throughput, average latency) come from the per-minute metric Hashes and
#     are combined by summing the buckets of the window.
#
#   * Distribution metrics (percentiles) are NOT additive and cannot be
#     recovered from the bucket sums, so they are computed from the raw event
#     latencies in the Search index. Here we use the server-side variant
#     FT.AGGREGATE ... REDUCE QUANTILE (option B in a4-redis-design.md §5.6);
#     the application computes them exactly in Python (option A).

set -u
cd "$(dirname "$0")"
. ./lib.sh

NOW=$(now_ms)
CUR=$(minute_of "$NOW")
START=$(( CUR - 4 * 60000 ))         # oldest minute of a 5-minute window
END=$(( CUR + 60000 - 1 ))           # last millisecond of the current minute

metrics_for() {
    local v=$1
    local vq
    vq=$(printf '%s' "$v" | sed 's/-/\\-/g')   # escape '-' for the TAG filter

    note "Additive metrics: read the 5 per-minute buckets and sum them."
    local i m count=0 t
    for i in 0 1 2 3 4; do
        m=$(( CUR - i * 60000 ))
        run HGETALL "metrics:$v:$m"
        t=$($REDIS_CLI HGET "metrics:$v:$m" total)
        count=$(( count + ${t:-0} ))
    done
    note "request_count = sum(total), error_count = sum(errors),"
    note "error_rate = errors/total, throughput = total/(5*60),"
    note "average_latency = sum(latency_sum_ms)/total."
    note "The app sums these bucket counters in Python; here request_count = $count."

    note "Distribution metrics (percentiles): this is exactly what the app runs."
    note "It fetches the window's latencies from the index (LIMIT sized to the"
    note "request_count above), then sorts and computes exact p50/p95/p99 in"
    note "Python (R-7 interpolation). Redis returns the values; the percentile"
    note "math is client-side, just like the additive sums above."
    run FT.SEARCH idx:events \
        "@version_id:{$vq} @timestamp_ms:[$START $END]" \
        RETURN 1 latency_ms LIMIT 0 "$count" DIALECT 2

    note "Alternative (NOT used by the app): Redis can compute the percentiles"
    note "server-side with FT.AGGREGATE ... REDUCE QUANTILE. This is option B in"
    note "a4-redis-design.md §5.6 and is approximate, so its p50/p95/p99 may"
    note "differ slightly from the app's exact values."
    run FT.AGGREGATE idx:events \
        "@version_id:{$vq} @timestamp_ms:[$START $END]" \
        LOAD 1 @latency_ms \
        GROUPBY 0 \
        REDUCE QUANTILE 2 @latency_ms 0.5 AS p50 \
        REDUCE QUANTILE 2 @latency_ms 0.95 AS p95 \
        REDUCE QUANTILE 2 @latency_ms 0.99 AS p99 \
        DIALECT 2
}

section "Q9 — Metrics for a version over a 5-minute window ($V1)"
metrics_for "$V1"

section "Q10 — Compare the same metrics for two versions ($V1 vs $V2)"
note "Q10 is Q9 applied to two versions over identical time boundaries."
note "--- $V1 ---"
metrics_for "$V1"
note "--- $V2 (seeded as faster and more reliable) ---"
metrics_for "$V2"

#!/usr/bin/env bash
#
# Q9-Q10 — monitoring metrics and version comparison.
#
# Two families of metrics are served by different Redis structures:
#
#   * Additive metrics: per-minute Hashes store request counts,
#     error counts and latency sums.
#
#   * Distribution metrics: per-minute t-digests store approximate
#     latency distributions, allowing percentile estimation.
#
# The window_metrics Redis Function aggregates the counters, merges
# the t-digests and computes all monitoring metrics server-side.
#
# This corresponds to the current application implementation (option C).

set -u
cd "$(dirname "$0")"
. ./lib.sh

WINDOW=60
WINDOW_SECONDS=$(( WINDOW * 60 ))

NOW=$(now_ms)
CUR=$(minute_of "$NOW")


# --- Inspect the underlying Redis structures -----------------------------

inspect_buckets() {
    local v=$1
    local i m

    note "Inspect existing metric Hashes and latency t-digests."

    for (( i=0; i<WINDOW; i++ )); do

        m=$(( CUR - i * 60000 ))

        if [ "$($REDIS_CLI --raw EXISTS "metrics:$v:$m")" = "1" ]; then
            run HGETALL "metrics:$v:$m"
        fi

        if [ "$($REDIS_CLI --raw EXISTS "latency:$v:$m")" = "1" ]; then
            run TDIGEST.INFO "latency:$v:$m"
        fi

    done
}


# --- Compute metrics using the Redis Function ----------------------------

metrics_for() {
    local v=$1
    local i m
    local -a keys

    # KEYS[1]: version metadata.
    keys=("version:$v")

    # KEYS[2 .. n+1]: per-minute metric Hashes.
    for (( i=0; i<WINDOW; i++ )); do
        m=$(( CUR - i * 60000 ))
        keys+=("metrics:$v:$m")
    done

    # KEYS[n+2 .. 2n+1]: per-minute latency t-digests.
    for (( i=0; i<WINDOW; i++ )); do
        m=$(( CUR - i * 60000 ))
        keys+=("latency:$v:$m")
    done

    # KEYS[2n+2]: temporary merged t-digest.
    keys+=("latency-merge:$v")

    note "Compute all monitoring metrics inside Redis."

    run FCALL window_metrics "${#keys[@]}" \
        "${keys[@]}" \
        "$WINDOW" "$WINDOW_SECONDS"
}


# --- Q9: Monitoring metrics for one version ------------------------------

section "Q9 — Metrics for a version over a $WINDOW-minute window ($V1)"

note "Additive metrics are stored in per-minute Hashes."
note "Latency distributions are stored in per-minute t-digests."

inspect_buckets "$V1"

note "The window_metrics function:"
note "  1. Reads and sums the per-minute counters."
note "  2. Calculates error rate, throughput and average latency."
note "  3. Merges the existing t-digests with TDIGEST.MERGE."
note "  4. Estimates p50, p95 and p99 with TDIGEST.QUANTILE."
note "  5. Deletes the temporary merged t-digest."

metrics_for "$V1"

note "Verify that the temporary merged t-digest was removed."

run EXISTS "latency-merge:$V1"


# --- Q10: Compare two versions -------------------------------------------

section "Q10 — Compare monitoring metrics ($V1 vs $V2)"

note "Q10 applies Q9 to two versions over identical time boundaries."

note "--- $V1 ---"
metrics_for "$V1"

note "--- $V2 (seeded as faster and more reliable) ---"
metrics_for "$V2"

note "Verify that neither temporary merged t-digest remains."

run EXISTS "latency-merge:$V1" "latency-merge:$V2"

note "Q9-Q10 done."
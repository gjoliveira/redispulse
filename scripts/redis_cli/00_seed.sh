#!/usr/bin/env bash
#
# Seed a small, fixed, known dataset for the query demonstrations, using only
# native Redis commands (no Python). The dataset is deterministic, so the
# Q1-Q11 scripts produce predictable output every time.
#
# All keys use the cli-demo / cli-v1 / cli-v2 identifiers, so this never
# touches the application's own data. The seed first removes any previous
# cli-* demo keys, making the whole thing reproducible: a fresh run starts
# from a clean demo namespace.
#
# What it creates:
#   - 1 model (cli-demo) and 2 versions (cli-v1, cli-v2)
#   - 18 inference events with chosen latencies and a few errors
#   - the matching per-minute metric buckets and latency t-digests
#   - the RedisPulse metrics functions
#   - the idx:events Search index, if it does not already exist
#
# Timestamps are placed in the last ~3 minutes, so a 5-minute window sees
# every event.

set -u
cd "$(dirname "$0")"
. ./lib.sh

# --- 1. Reset the demo namespace (reproducibility) --------------------------

note "Removing any previous cli-* demo keys so the seed is reproducible."
for pattern in \
    "model:cli-*" "version:cli-*" "versions:cli-*" \
    "events:cli-*" "event:cli-*" "metrics:cli-*" \
    "latency:cli-*" "latency-merge:cli-*" \
    "request-used:cli-*" "version-used:cli-*" "model-used:cli-*"; do
    # Collect matching keys and delete them in one go, if any.
    keys=$($REDIS_CLI --scan --pattern "$pattern")
    if [ -n "$keys" ]; then
        # shellcheck disable=SC2086
        $REDIS_CLI DEL $keys >/dev/null
    fi
done
$REDIS_CLI SREM models "$MODEL" cli-scratch >/dev/null 2>&1 || true

# --- 2. Search index --------------------------------------------------------

if $REDIS_CLI FT._LIST | grep -q "idx:events"; then
    note "Search index idx:events already exists."
else
    note "Creating the idx:events Search index over event: hashes."
    $REDIS_CLI FT.CREATE idx:events ON HASH PREFIX 1 "event:" SCHEMA \
        model_id TAG version_id TAG \
        timestamp_ms NUMERIC SORTABLE \
        latency_ms NUMERIC status TAG error_message TEXT >/dev/null
fi

# --- Redis Functions -------------------------------------------------------

note "Loading the RedisPulse metrics functions."
$REDIS_CLI -e -x FUNCTION LOAD REPLACE \
    < ../../app/redis_functions.lua >/dev/null || exit 1

# --- 3. Model and versions --------------------------------------------------

# Reference time for the synthetic demonstration dataset.
NOW=$(now_ms)

# Simulate registration before the earliest inference event.
# This is historical demo data, not a live registration.
CREATED_AT_MS=$(( NOW - 180 * 1000 ))

$REDIS_CLI HSET "model:$MODEL" \
    model_id "$MODEL" name "CLI demo model" \
    description "Fixed dataset for the native query scripts" \
    created_at_ms "$CREATED_AT_MS" status active >/dev/null

$REDIS_CLI SADD models "$MODEL" >/dev/null

for v in "$V1" "$V2"; do
    $REDIS_CLI HSET "version:$v" \
        version_id "$v" model_id "$MODEL" version_label "$v" \
        context_window 4096 \
        created_at_ms "$CREATED_AT_MS" status active >/dev/null

    $REDIS_CLI SADD "versions:$MODEL" "$v" >/dev/null
done

# --- 4. Events --------------------------------------------------------------

# add_event <version> <id> <seconds_ago> <latency> <status> [err_type] [err_msg]
add_event() {
    local v=$1 id=$2 ago=$3 lat=$4 status=$5 etype=${6:-} emsg=${7:-}
    local ts minute expireat digest_expireat
    ts=$(( NOW - ago * 1000 ))
    minute=$(minute_of "$ts")
    expireat=$(( minute / 1000 + 604800 + 60 ))
    digest_expireat=$(( minute / 1000 + 86400 + 60 ))

    # The individually addressable event Hash (indexed by Redis Search).
    if [ "$status" = "error" ]; then
        $REDIS_CLI HSET "event:$id" \
            request_id "$id" model_id "$MODEL" version_id "$v" \
            timestamp_ms "$ts" input_tokens 100 output_tokens 50 \
            latency_ms "$lat" status "$status" \
            error_type "$etype" error_message "$emsg" >/dev/null
    else
        $REDIS_CLI HSET "event:$id" \
            request_id "$id" model_id "$MODEL" version_id "$v" \
            timestamp_ms "$ts" input_tokens 100 output_tokens 50 \
            latency_ms "$lat" status "$status" >/dev/null
    fi
    $REDIS_CLI EXPIRE "event:$id" 86400 >/dev/null

    # The per-version Stream (recent-history view).
    if [ "$status" = "error" ]; then
        $REDIS_CLI XADD "events:$v" '*' \
            request_id "$id" model_id "$MODEL" version_id "$v" \
            timestamp_ms "$ts" input_tokens 100 output_tokens 50 \
            latency_ms "$lat" status "$status" \
            error_type "$etype" error_message "$emsg" >/dev/null
    else
        $REDIS_CLI XADD "events:$v" '*' \
            request_id "$id" model_id "$MODEL" version_id "$v" \
            timestamp_ms "$ts" input_tokens 100 output_tokens 50 \
            latency_ms "$lat" status "$status" >/dev/null
    fi

    # Usage / duplicate markers.
    $REDIS_CLI SET "request-used:$id" 1 >/dev/null
    $REDIS_CLI SET "version-used:$v" 1 >/dev/null
    $REDIS_CLI SET "model-used:$MODEL" 1 >/dev/null

    # Per-minute metric counters.
    $REDIS_CLI HINCRBY "metrics:$v:$minute" total 1 >/dev/null
    $REDIS_CLI HINCRBYFLOAT "metrics:$v:$minute" latency_sum_ms "$lat" >/dev/null
    if [ "$status" = "error" ]; then
        $REDIS_CLI HINCRBY "metrics:$v:$minute" errors 1 >/dev/null
    fi
    $REDIS_CLI EXPIREAT "metrics:$v:$minute" "$expireat" >/dev/null

    # Per-minute latency t-digest.
    $REDIS_CLI -e FCALL record_latency 1 \
        "latency:$v:$minute" \
        "$lat" "$digest_expireat" >/dev/null || exit 1
}

TIMEOUT_MSG="Upstream timeout after 30 seconds"
RATELIMIT_MSG="Rate limit exceeded for this deployment"

# cli-v1: 10 events, 2 timeout errors, a clear latency tail (900, 1100 ms).
add_event "$V1" "$V1-01" 170 100  success
add_event "$V1" "$V1-02" 160 120  success
add_event "$V1" "$V1-03" 150 140  success
add_event "$V1" "$V1-04" 140 160  success
add_event "$V1" "$V1-05" 130 180  success
add_event "$V1" "$V1-06" 120 200  success
add_event "$V1" "$V1-07" 110 220  success
add_event "$V1" "$V1-08" 100 240  success
add_event "$V1" "$V1-09"  90 900  error timeout "$TIMEOUT_MSG"
add_event "$V1" "$V1-10"  80 1100 error timeout "$TIMEOUT_MSG"

# cli-v2: 8 events, 1 rate-limit error, lower latencies overall.
add_event "$V2" "$V2-01" 165 90   success
add_event "$V2" "$V2-02" 155 100  success
add_event "$V2" "$V2-03" 145 110  success
add_event "$V2" "$V2-04" 135 130  success
add_event "$V2" "$V2-05" 125 150  success
add_event "$V2" "$V2-06" 115 170  success
add_event "$V2" "$V2-07" 105 190  success
add_event "$V2" "$V2-08"  95 600  error rate_limit "$RATELIMIT_MSG"

note "Seeded: model $MODEL, versions $V1 (10 events) and $V2 (8 events)."

#!/usr/bin/env bash
#
# Q4-Q6 — ingesting and reading inference events.
#
# Q4 shows a single ingestion as a MULTI/EXEC transaction, writing all the
# related keys together (Stream entry, event Hash, usage markers, metric
# counters and latency t-digest). Q5 reads one event by ID.
# Q6 reads the most recent events of a version from its Stream.

set -u
cd "$(dirname "$0")"
. ./lib.sh


# --- Q4: Ingest an inference event ----------------------------------------

section "Q4 — Ingest one inference event and update its metrics (MULTI/EXEC)"

NOW=$(now_ms)
TS=$(( NOW - 5000 ))
MINUTE=$(minute_of "$TS")

# Counter Hash retention: 7 days.
EXPIREAT=$(( MINUTE / 1000 + 604800 + 60 ))

# Latency t-digest retention: 24 hours.
DIGEST_EXPIREAT=$(( MINUTE / 1000 + 86400 + 60 ))

# Stream trim cutoff: 24 hours ago.
CUTOFF=$(( NOW - 86400000 ))

ID="$V1-live"
LATENCY=275.5


# Validate the request ID.

note "Check whether the request ID has already been used."

run EXISTS "event:$ID"
run EXISTS "request-used:$ID"

EVENT_EXISTS=$($REDIS_CLI -e --raw EXISTS "event:$ID") || exit 1
REQUEST_USED=$($REDIS_CLI -e --raw EXISTS "request-used:$ID") || exit 1

if [ "$EVENT_EXISTS" != "0" ] || [ "$REQUEST_USED" != "0" ]; then
    echo "Duplicate request ID: $ID" >&2
    echo "Run 00_seed.sh before repeating this demo." >&2
    exit 1
fi


# Validate the model and version.

note "Check the model and version metadata."

run HGETALL "model:$MODEL"
run HGETALL "version:$V1"

MODEL_STATUS=$($REDIS_CLI -e --raw HGET "model:$MODEL" status) || exit 1
VERSION_STATUS=$($REDIS_CLI -e --raw HGET "version:$V1" status) || exit 1
VERSION_MODEL=$($REDIS_CLI -e --raw HGET "version:$V1" model_id) || exit 1

if [ "$VERSION_MODEL" != "$MODEL" ]; then
    echo "Invalid model or version relationship" >&2
    exit 1
fi

if [ "$MODEL_STATUS" != "active" ] || [ "$VERSION_STATUS" != "active" ]; then
    echo "Model or version is missing or archived" >&2
    exit 1
fi


# Demonstrate the ingestion transaction.

note "The application uses WATCH/MULTI/EXEC with optimistic locking."
note "It validates watched keys and retries if they change before EXEC."
note "This controlled CLI demo validates before WATCH and does not retry."

# Build the transaction once, then both print and execute it.

read -r -d '' TXN <<EOF || true
WATCH event:$ID request-used:$ID version:$V1 model:$MODEL
MULTI
XADD events:$V1 * request_id $ID model_id $MODEL version_id $V1 timestamp_ms $TS input_tokens 120 output_tokens 40 latency_ms $LATENCY status success
XTRIM events:$V1 MINID $CUTOFF
HSET event:$ID request_id $ID model_id $MODEL version_id $V1 timestamp_ms $TS input_tokens 120 output_tokens 40 latency_ms $LATENCY status success
EXPIRE event:$ID 86400
SET request-used:$ID 1
SET version-used:$V1 1
SET model-used:$MODEL 1
HINCRBY metrics:$V1:$MINUTE total 1
HINCRBYFLOAT metrics:$V1:$MINUTE latency_sum_ms $LATENCY
EXPIREAT metrics:$V1:$MINUTE $EXPIREAT
FCALL record_latency 1 latency:$V1:$MINUTE $LATENCY $DIGEST_EXPIREAT
EXEC
EOF

printf '\n%s\n\n' "$TXN"

if ! printf '%s\n' "$TXN" | $REDIS_CLI -e; then
    echo "Ingestion transaction failed" >&2
    exit 1
fi


# Verify the stored event and aggregates.

note "Verify the request usage marker."

run EXISTS "request-used:$ID"

note "Verify the stored event Hash."

run HGETALL "event:$ID"

note "Inspect the updated per-minute metric counters."

run HGETALL "metrics:$V1:$MINUTE"

note "Inspect the updated per-minute latency t-digest."

run TDIGEST.INFO "latency:$V1:$MINUTE"


# --- Q5: Retrieve an inference event -------------------------------------

section "Q5 — Retrieve an inference event by request ID"

note "A direct Hash lookup by key."

run HGETALL "event:$V1-03"

note "An unknown request ID simply returns an empty Hash."

run HGETALL "event:does-not-exist"


# --- Q6: Retrieve recent inference events --------------------------------

section "Q6 — Retrieve the latest K events for a version, newest first"

note "XREVRANGE walks the version Stream backwards; COUNT limits the result."
note "Like the app, the lower bound excludes entries older than 24h: the"
note "exclusive min ID (cutoff-0 with a leading '(' means 'after this')."
note "The application also caps K at 100."

NOW=$(now_ms)
CUTOFF=$(( NOW - 86400000 ))

run XREVRANGE "events:$V1" + "($CUTOFF-0" COUNT 3

note "Q4-Q6 done."
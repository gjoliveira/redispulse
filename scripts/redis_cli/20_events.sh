#!/usr/bin/env bash
#
# Q4-Q6 — ingesting and reading inference events.
#
# Q4 shows a single ingestion as a MULTI/EXEC transaction, writing all the
# related keys together (Stream entry, event Hash, usage marker, metric
# counters). Q5 reads one event by ID. Q6 reads the most recent events of a
# version from its Stream.

set -u
cd "$(dirname "$0")"
. ./lib.sh

section "Q4 — Ingest one inference event and update its metrics (MULTI/EXEC)"

NOW=$(now_ms)
TS=$(( NOW - 5000 ))                 # 5 seconds ago, inside the 24h window
MINUTE=$(minute_of "$TS")
EXPIREAT=$(( MINUTE / 1000 + 604800 + 60 ))
CUTOFF=$(( NOW - 86400000 ))         # Stream trim cutoff: 24h ago
ID="$V1-live"

note "This mirrors RedisEventStore.ingest_event. The app first WATCHes the"
note "keys it depends on and checks them (optimistic locking), then queues"
note "all writes between MULTI and EXEC so they commit together. On a watched"
note "key changing, the real code retries; a flat script cannot branch or"
note "retry, so run this via run_all.sh (which reseeds) for a clean state."

# Build the transaction once, then both print and execute it.
read -r -d '' TXN <<EOF || true
WATCH event:$ID request-used:$ID version:$V1 model:$MODEL
EXISTS event:$ID
EXISTS request-used:$ID
HGETALL model:$MODEL
HGETALL version:$V1
MULTI
XADD events:$V1 * request_id $ID model_id $MODEL version_id $V1 timestamp_ms $TS input_tokens 120 output_tokens 40 latency_ms 275.5 status success
XTRIM events:$V1 MINID $CUTOFF
HSET event:$ID request_id $ID model_id $MODEL version_id $V1 timestamp_ms $TS input_tokens 120 output_tokens 40 latency_ms 275.5 status success
EXPIRE event:$ID 86400
SET request-used:$ID 1
SET version-used:$V1 1
SET model-used:$MODEL 1
HINCRBY metrics:$V1:$MINUTE total 1
HINCRBYFLOAT metrics:$V1:$MINUTE latency_sum_ms 275.5
EXPIREAT metrics:$V1:$MINUTE $EXPIREAT
EXEC
EOF

printf '\n%s\n\n' "$TXN"
printf '%s\n' "$TXN" | $REDIS_CLI

note "The EXISTS checks above are how the app detects a duplicate request ID"
note "(it aborts when either is 1). The marker now exists:"
run EXISTS "request-used:$ID"

section "Q5 — Retrieve an inference event by request ID"

note "A direct Hash lookup by key."
run HGETALL "event:$V1-03"

note "An unknown request ID simply returns an empty Hash."
run HGETALL "event:does-not-exist"

section "Q6 — Retrieve the latest K events for a version, newest first"

note "XREVRANGE walks the version Stream backwards; COUNT limits the result."
note "Like the app, the lower bound excludes entries older than 24h: the"
note "exclusive min ID (cutoff-0 with a leading '(' means 'after this')."
note "(The application also caps K at 100.)"
run XREVRANGE "events:$V1" + "($CUTOFF-0" COUNT 3

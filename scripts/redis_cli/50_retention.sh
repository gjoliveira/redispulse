#!/usr/bin/env bash
#
# Q11 — Retention of events, Streams, metrics and latency distributions.
#
# Retention policies:
#
#   * Event Hashes: 24 hours after ingestion.
#   * Streams: entries older than 24 hours are trimmed by Stream ID.
#   * Metric Hashes: 7 days after the end of their minute bucket.
#   * Latency t-digests: 24 hours after the end of their minute bucket.
#   * Usage markers: permanent, with no expiration.
#   * Merged t-digests: deleted after metric computation.
#
# This script inspects existing TTLs and demonstrates Stream trimming
# using an isolated temporary Stream.

set -u
cd "$(dirname "$0")"
. ./lib.sh

NOW=$(now_ms)
CUTOFF=$(( NOW - 86400000 ))

EVENT_ID="$V1-01"
DEMO_STREAM="events:cli-retention-demo"

section "Q11 — Retention of events, Streams, and metrics"


# --- Event Hash retention ------------------------------------------------

note "Event Hashes carry a 24-hour TTL, set at ingestion."
note "TTL returns the remaining lifetime in seconds."

run TTL "event:$EVENT_ID"


# --- Metric Hash and t-digest retention ----------------------------------

# Use the event timestamp to locate an existing minute bucket.

EVENT_TS=$($REDIS_CLI -e --raw HGET "event:$EVENT_ID" timestamp_ms) || exit 1

if [[ ! "$EVENT_TS" =~ ^[0-9]+$ ]]; then
    echo "Seeded event not found. Run 00_seed.sh first." >&2
    exit 1
fi

MINUTE=$(minute_of "$EVENT_TS")

note "Metric Hashes expire 7 days after the end of their minute bucket."

run TTL "metrics:$V1:$MINUTE"

note "Latency t-digests expire 24 hours after the end of their minute bucket."

run TTL "latency:$V1:$MINUTE"


# --- Permanent usage markers ---------------------------------------------

note "Usage markers do not expire."
note "They preserve request uniqueness and registry deletion restrictions."
note "TTL returns -1 for an existing key without expiration."

run TTL "request-used:$EVENT_ID"
run TTL "version-used:$V1"
run TTL "model-used:$MODEL"


# --- Temporary merged t-digests ------------------------------------------

note "Merged t-digests are temporary and deleted by window_metrics."
note "TTL returns -2 when the key does not exist."

run TTL "latency-merge:$V1"
run TTL "latency-merge:$V2"


# --- Stream retention ----------------------------------------------------

note "Streams use entry-level trimming rather than a key-level TTL."

run TTL "events:$V1"

note "Inspect the seeded version Stream before trimming."

run XLEN "events:$V1"

note "Trim entries with Stream IDs older than 24 hours."

run XTRIM "events:$V1" MINID "$CUTOFF"

note "The recent seeded entries should remain unchanged."

run XLEN "events:$V1"


# --- Demonstrate actual removal of an old Stream entry -------------------

note "Create an isolated temporary Stream to demonstrate retention."

OLD_ID=$(( NOW - 90000000 ))
RECENT_ID=$(( NOW - 60000 ))

# Remove any previous temporary demonstration Stream.

run DEL "$DEMO_STREAM"

note "Insert one entry from 25 hours ago and one from 1 minute ago."

run XADD "$DEMO_STREAM" "$OLD_ID-0" \
    request_id retention-old \
    timestamp_ms "$OLD_ID"

run XADD "$DEMO_STREAM" "$RECENT_ID-0" \
    request_id retention-recent \
    timestamp_ms "$RECENT_ID"

note "Before trimming: both entries exist."

run XLEN "$DEMO_STREAM"
run XRANGE "$DEMO_STREAM" - +

note "Apply the same 24-hour retention policy."

run XTRIM "$DEMO_STREAM" MINID "$CUTOFF"

note "After trimming: only the recent entry remains."

run XLEN "$DEMO_STREAM"
run XRANGE "$DEMO_STREAM" - +


# --- Cleanup -------------------------------------------------------------

note "Remove the temporary demonstration Stream."

run DEL "$DEMO_STREAM"
run EXISTS "$DEMO_STREAM"

note "Q11 done."
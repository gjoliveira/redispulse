#!/usr/bin/env bash
#
# Q11 — expire old events and metrics, including Stream retention.
#
# Raw events expire after 24 hours (a TTL on each event Hash); the per-version
# Stream is trimmed by minimum ID; metric buckets expire 7 days after their
# minute. This script shows the TTLs the ingestion already set, then the
# trimming command used for retention.

set -u
cd "$(dirname "$0")"
. ./lib.sh

NOW=$(now_ms)

section "Q11 — Retention of events, Streams, and metrics"

note "Event Hashes carry a 24-hour TTL, set at ingestion (EXPIRE event:<id>)."
note "TTL returns the remaining seconds (close to 86400 for a fresh event)."
run TTL "event:$V1-01"

note "Metric buckets carry a ~7-day TTL (EXPIREAT, 7 days after the minute)."
MIN=$(minute_of "$NOW")
run TTL "metrics:$V1:$MIN"

note "The version Stream grows as events are appended; XLEN is its length."
run XLEN "events:$V1"

note "Stream retention trims entries older than 24h by minimum ID (XTRIM"
note "MINID). With a recent demo nothing is old enough to remove yet, so this"
note "reports 0 trimmed — the command is what the retention job runs."
CUTOFF=$(( NOW - 86400000 ))
run XTRIM "events:$V1" MINID "$CUTOFF"

note "For comparison, trimming to 'keep at most N entries' uses MAXLEN:"
run XTRIM "events:$V1" MAXLEN 100
run XLEN "events:$V1"

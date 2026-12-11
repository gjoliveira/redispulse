#!/usr/bin/env bash
#
# Q7-Q8 — filtering and full-text search over event Hashes via Redis Search.
#
# Both queries run against the idx:events index. Q7 combines tag, numeric and
# range filters and demonstrates projection (RETURN). Q8 adds full-text
# matching over the error message. DIALECT 2 is the query syntax the
# application uses. Version IDs contain a hyphen, which is a special character
# in a TAG filter, so it is escaped as cli\-v1.

set -u
cd "$(dirname "$0")"
. ./lib.sh

NOW=$(now_ms)
START=$(( NOW - 60 * 60000 ))
END=$NOW


# --- Q7: Filter inference events -----------------------------------------

section "Q7 — Filter events by version, time, status, and latency"

note "Failed events of $V1 in the last 60 minutes with latency >= 500 ms,"
note "newest first. The two seeded timeout errors (900, 1100 ms) match."

run FT.SEARCH idx:events \
    "@version_id:{cli\\-v1} @timestamp_ms:[$START $END] @status:{error} @latency_ms:[500 +inf]" \
    SORTBY timestamp_ms DESC LIMIT 0 100 DIALECT 2


# Retrieve only the matching event keys.

note "NOCONTENT returns only the matching keys (IDs), no fields."

run FT.SEARCH idx:events \
    "@version_id:{cli\\-v1} @timestamp_ms:[$START $END] @status:{error} @latency_ms:[500 +inf]" \
    NOCONTENT SORTBY timestamp_ms DESC LIMIT 0 100 DIALECT 2


# Retrieve only selected fields.

note "Projection: RETURN only selected fields instead of the whole Hash."

run FT.SEARCH idx:events \
    "@version_id:{cli\\-v1} @timestamp_ms:[$START $END] @status:{error} @latency_ms:[500 +inf]" \
    RETURN 2 latency_ms status \
    SORTBY timestamp_ms DESC LIMIT 0 100 DIALECT 2


# --- Q8: Search error messages -------------------------------------------

section "Q8 — Search error messages by keyword"

note "Full-text match on error_message, restricted to errors."
note "Scoped to the demo model's two versions and the last 60 minutes."
note "Drop the version filter to search every version's errors at once."

run FT.SEARCH idx:events \
    "@status:{error} @error_message:timeout @version_id:{cli\\-v1|cli\\-v2} @timestamp_ms:[$START $END]" \
    RETURN 3 version_id error_type error_message \
    SORTBY timestamp_ms DESC LIMIT 0 100 DIALECT 2

note "The same keyword search, narrowed to a single version."

run FT.SEARCH idx:events \
    "@status:{error} @error_message:timeout @version_id:{cli\\-v1} @timestamp_ms:[$START $END]" \
    NOCONTENT SORTBY timestamp_ms DESC LIMIT 0 100 DIALECT 2

note "Q7-Q8 done."
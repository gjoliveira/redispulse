
import re
from pathlib import Path

import redis
from redis.commands.search.query import Query

from app.schemas import InferenceEvent
from app.utils.time import now_ms, truncate_ms, redis_time_ms


def error_keyword_terms(keyword: str) -> str:
    """Redis Search terms for an error-message keyword.

    Each part is a prefix match ("time" finds "timeout"), and "_" or "-"
    split parts, so "rate_limit" finds "Rate limit exceeded". Redis Search
    needs at least 2 characters for a prefix, so 1-character parts match
    exactly.
    """
    parts = re.split(r"[_-]", keyword)
    return " ".join(p + "*" if len(p) >= 2 else p for p in parts)

MINUTE_MS = 60_000

# Raw events (event Hashes and Stream entries) are kept for 24 hours.
RAW_RETENTION_S = 86_400
RAW_RETENTION_MS = RAW_RETENTION_S * 1000

# Per-minute metrics buckets are kept for seven days after their minute.
METRICS_RETENTION_S = 7 * 86_400

# Accepted event timestamps, relative to the application clock:
#   now - MAX_EVENT_AGE_MS  <=  timestamp_ms  <=  now + MAX_CLOCK_SKEW_MS
#
# * Older events are already outside the raw-event retention window, and
#   (since buckets are keyed by event time) could otherwise recreate a
#   metrics bucket that Redis has already expired.
# * A small future tolerance absorbs producer/consumer clock skew while
#   preventing far-future buckets that no monitoring window would read.
MAX_EVENT_AGE_MS = RAW_RETENTION_MS # 24 hours
MAX_CLOCK_SKEW_MS = 60_000 # 1 minute



# Per-minute latency t-digests (latency:<version_id>:<minute_ms>) feed the
# percentiles. A digest takes ~10 KB whatever it holds (vs ~70 bytes for a
# counter Hash), so it is kept as long as the raw events (24 hours), the
# horizon percentiles had when they were computed from raw events, rather
# than the 7 days of the counter buckets.
DIGEST_RETENTION_S = RAW_RETENTION_S

# Redis Functions library computing the window metrics server-side.
FUNCTIONS_PATH = Path(__file__).with_name("redis_functions.lua")

# Fields returned by get_metrics, with their value when there is no data.
METRIC_DEFAULTS = {
    "request_count": 0,
    "error_count": 0,
    "error_rate": 0.0,
    "average_latency_ms": None,
    "throughput_rps": 0.0,
    "p50_latency_ms": None,
    "p95_latency_ms": None,
    "p99_latency_ms": None,
}


class RedisEventStore:
    def __init__(self, client: redis.Redis):
        self.client = client
        self._functions_loaded = False

    def ensure_functions(self) -> None:
        """Load (or replace) the metrics library in Redis. Idempotent."""
        self.client.execute_command(
            "FUNCTION", "LOAD", "REPLACE", FUNCTIONS_PATH.read_text()
        )
        self._functions_loaded = True

    def _require_functions(self) -> None:
        # Loaded once per store, before the first command that calls them:
        # a missing function inside MULTI would fail only at EXEC, after the
        # other queued writes were already applied.
        if not self._functions_loaded:
            self.ensure_functions()

    def ingest_event(self, event: InferenceEvent) -> bool:
        event_key = f"event:{event.request_id}"
        request_used_key = f"request-used:{event.request_id}"
        stream_key = f"events:{event.version_id}"
        version_key = f"version:{event.version_id}"
        model_key = f"model:{event.model_id}"

        # Redis Hashes and Streams cannot store None values.
        data = event.model_dump(exclude_none=True)

        # Validate the event time before touching Redis (see the
        # MAX_EVENT_AGE_MS / MAX_CLOCK_SKEW_MS policy above).
        current_time_ms = truncate_ms(now_ms())

        if not (
            current_time_ms - MAX_EVENT_AGE_MS
            <= event.timestamp_ms
            <= current_time_ms + MAX_CLOCK_SKEW_MS
        ):
            raise ValueError(
                "Event timestamp outside the accepted ingestion window"
            )

        # Group metrics by the event's own minute (UTC), per the design.
        minute_ms = (event.timestamp_ms // MINUTE_MS) * MINUTE_MS # round down to the minute (18:24:05.123 -> 18:24:00.000)
        metrics_key = f"metrics:{event.version_id}:{minute_ms}"
        digest_key = f"latency:{event.version_id}:{minute_ms}"

        self._require_functions()

        with self.client.pipeline() as pipe:
            while True:
                try:
                    pipe.watch(event_key, request_used_key, version_key, model_key)

                    # Reject duplicate request IDs.
                    if pipe.exists(event_key) or pipe.exists(request_used_key):
                        pipe.unwatch()
                        return False

                    # Validate the model and version relationship.
                    model = pipe.hgetall(model_key)
                    version = pipe.hgetall(version_key)

                    if (
                        not model
                        or not version
                        or version.get("model_id") != event.model_id
                    ):
                        pipe.unwatch()
                        raise ValueError("Invalid model or version")

                    if (
                        model.get("status") != "active"
                        or version.get("status") != "active"
                    ):
                        pipe.unwatch()
                        raise ValueError("Model or version is archived")

                    # Stream IDs use the server clock; so must the cutoff.
                    cutoff_ms = redis_time_ms(pipe) - RAW_RETENTION_MS

                    pipe.multi()

                    # Store in the version's Stream.
                    pipe.xadd(stream_key, data)

                    pipe.xtrim(
                        stream_key,
                        minid=str(cutoff_ms),
                        approximate=False,
                    )

                    # Store the individually addressable Hash.
                    pipe.hset(event_key, mapping=data)

                    pipe.expire(event_key, RAW_RETENTION_S)
                    pipe.set(request_used_key, 1)

                    # Remember that these records have been used.
                    pipe.set(f"model-used:{event.model_id}", 1)
                    pipe.set(f"version-used:{event.version_id}", 1)


                    # Update monitoring counters.
                    pipe.hincrby(metrics_key, "total", 1)

                    pipe.hincrbyfloat(
                        metrics_key,
                        "latency_sum_ms",
                        event.latency_ms,
                    )

                    if event.status == "error":
                        pipe.hincrby(metrics_key, "errors", 1)

                    # Retain the minute bucket for seven days after its
                    # minute. The timestamp policy keeps this in the future.
                    pipe.expireat(
                        metrics_key,
                        minute_ms // 1000 + METRICS_RETENTION_S + 60,
                    )

                    # Add the latency to the minute's t-digest (percentiles).
                    pipe.execute_command(
                        "FCALL", "record_latency", 1, digest_key,
                        event.latency_ms,
                        minute_ms // 1000 + DIGEST_RETENTION_S + 60,
                    )


                    pipe.execute()
                    return True

                except redis.WatchError:
                    continue

    def get_event(self, request_id: str) -> InferenceEvent | None:
        data = self.client.hgetall(f"event:{request_id}")

        if not data:
            return None

        return InferenceEvent.model_validate(data)

    
    def get_latest_events(
        self,
        version_id: str,
        limit: int = 10,
    ) -> list[InferenceEvent]:
        if not 1 <= limit <= 100:
            raise ValueError("Limit must be between 1 and 100")

        current_time_ms = redis_time_ms(self.client)
        cutoff_ms = current_time_ms - RAW_RETENTION_MS


        entries = self.client.xrevrange(
            f"events:{version_id}",
            min=f"({cutoff_ms}-0",
            count=limit,
        )

        return [
            InferenceEvent.model_validate(data)
            for _, data in entries
        ]
    
    def ensure_search_index(self) -> None:
        # Avoid creating the same index twice.
        existing_indexes = self.client.execute_command("FT._LIST")

        if "idx:events" in existing_indexes:
            return

        self.client.execute_command(
            "FT.CREATE", "idx:events",
            "ON", "HASH",
            "PREFIX", 1, "event:",
            "SCHEMA",
            "model_id", "TAG",
            "version_id", "TAG",
            "timestamp_ms", "NUMERIC", "SORTABLE",
            "latency_ms", "NUMERIC",
            "status", "TAG",
            "error_message", "TEXT",
        )


    def filter_events(
        self,
        version_id: str,
        start_ms: int,
        end_ms: int,
        status: str | None = None,
        min_latency_ms: float | None = None,
        limit: int = 100,
        fields: list[str] | None = None,
    ) -> list[InferenceEvent] | list[dict]:

        if start_ms > end_ms:
            raise ValueError("Invalid time interval")

        if not 1 <= limit <= 100:
            raise ValueError("Limit must be between 1 and 100")

        if status not in (None, "success", "error"):
            raise ValueError("Invalid status")

        if min_latency_ms is not None and min_latency_ms < 0:
            raise ValueError("Invalid latency")

        allowed_fields = {
            "request_id",
            "model_id",
            "version_id",
            "timestamp_ms",
            "input_tokens",
            "output_tokens",
            "latency_ms",
            "status",
            "error_type",
            "error_message",
        }

        if fields is not None:
            if not fields or any(field not in allowed_fields for field in fields):
                raise ValueError("Invalid projection fields")

        safe_version = re.sub(
            r"([^A-Za-z0-9_])", r"\\\1", version_id
        )

        filters = [
            f"@version_id:{{{safe_version}}}",
            f"@timestamp_ms:[{start_ms} {end_ms}]",
        ]

        if status is not None:
            filters.append(f"@status:{{{status}}}")

        if min_latency_ms is not None:
            filters.append(
                f"@latency_ms:[{min_latency_ms} +inf]"
            )

        query = (
            Query(" ".join(filters))
            .sort_by("timestamp_ms", asc=False)
            .paging(0, limit)
            .dialect(2)
        )

        if fields is not None:
            query = query.return_fields(*fields)
        else:
            query = query.no_content()

        results = self.client.ft("idx:events").search(query)

        if fields is not None:
            return [
                {
                    field: getattr(doc, field)
                    for field in fields
                    if hasattr(doc, field)
                }
                for doc in results.docs
            ]

        event_keys = [doc.id for doc in results.docs]

        with self.client.pipeline() as pipe:
            for key in event_keys:
                pipe.hgetall(key)
            records = pipe.execute()

        return [
            InferenceEvent.model_validate(data)
            for data in records
            if data
        ]

        
    def search_errors(
        self,
        keyword: str,
        version_id: str | None = None,
        limit: int = 100,
        start_ms: int | None = None,
        end_ms: int | None = None,
    ) -> list[InferenceEvent]:
        # One keyword, ignoring surrounding punctuation ("timeout." -> "timeout").
        keyword = keyword.strip().strip(".,;:!?'\"()[]")
        if not re.fullmatch(r"[A-Za-z0-9]+(?:[_-][A-Za-z0-9]+)*", keyword):
            raise ValueError("Keyword must be a single word")

        if not 1 <= limit <= 100:
            raise ValueError("Limit must be between 1 and 100")

        filters = [
            "@status:{error}",
            f"@error_message:({error_keyword_terms(keyword)})",
        ]

        if version_id is not None:
            safe_version = re.sub(
                r"([^A-Za-z0-9_])", r"\\\1", version_id
            )
            filters.append(f"@version_id:{{{safe_version}}}")


        # Optional time interval.
        if start_ms is not None or end_ms is not None:
            if (
                start_ms is not None
                and end_ms is not None
                and start_ms > end_ms
            ):
                raise ValueError("Invalid time interval")

            start = start_ms if start_ms is not None else "-inf"
            end = end_ms if end_ms is not None else "+inf"

            filters.append(f"@timestamp_ms:[{start} {end}]")
        
        query = (
            Query(" ".join(filters))
            .no_content()
            .sort_by("timestamp_ms", asc=False)
            .paging(0, limit)
            .dialect(2)
        )

        results = self.client.ft("idx:events").search(query)

        with self.client.pipeline() as pipe:
            for doc in results.docs:
                pipe.hgetall(doc.id)
            records = pipe.execute()

        return [
            InferenceEvent.model_validate(data)
            for data in records
            if data
        ]

    
    def get_metrics(
        self,
        version_id: str,
        window_minutes: int = 5,
        end_ms: int | None = None,
    ) -> dict:
        """All monitoring metrics of a version over the last N minutes.

        Computed entirely inside Redis by the ``window_metrics`` function
        (app/redis_functions.lua): it checks the version, sums the
        per-minute counter Hashes, merges the per-minute latency t-digests
        and returns the finished metrics. Python only converts types.
        """
        if window_minutes not in (5, 15, 60):
            raise ValueError("Invalid monitoring window")

        if end_ms is None:
            end_ms = truncate_ms(now_ms())

        current_minute = (end_ms // MINUTE_MS) * MINUTE_MS
        minutes = [
            current_minute - i * MINUTE_MS for i in range(window_minutes)
        ]

        keys = (
            [f"version:{version_id}"]
            + [f"metrics:{version_id}:{m}" for m in minutes]
            + [f"latency:{version_id}:{m}" for m in minutes]
            + [f"latency-merge:{version_id}"]
        )

        self._require_functions()

        reply = self.client.execute_command(
            "FCALL", "window_metrics", len(keys), *keys,
            window_minutes, window_minutes * 60,
        )

        if reply is None:
            raise ValueError("Version does not exist")

        values = dict(zip(reply[::2], reply[1::2]))
        metrics = dict(METRIC_DEFAULTS)

        for name, value in values.items():
            metrics[name] = (
                int(value) if name in ("request_count", "error_count")
                else float(value)
            )

        return metrics

    
    
    def compare_versions(
        self,
        version_a: str,
        version_b: str,
        window_minutes: int = 5,
    ) -> dict:
        # One shared time boundary for both versions.
        end_ms = truncate_ms(now_ms())

        return {
            "version_a": {
                "id": version_a,
                "metrics": self.get_metrics(
                    version_a, window_minutes, end_ms
                ),
            },
            "version_b": {
                "id": version_b,
                "metrics": self.get_metrics(
                    version_b, window_minutes, end_ms
                ),
            },
        }

    
    def trim_version_stream(self, version_id: str) -> int:
        """Remove Stream entries older than 24 hours (Redis server time)."""

        cutoff_ms = redis_time_ms(self.client) - RAW_RETENTION_MS

        removed = self.client.xtrim(
            f"events:{version_id}",
            minid=str(cutoff_ms),
            approximate=False,
        )

        return removed


"""Event ingestion, queries, metrics and retention (RedisEventStore)."""

import pytest

from app.redis_events import DIGEST_RETENTION_S
from app.schemas import ModelCreate

MINUTE_MS = 60_000
DAY_MS = 86_400_000


def bucket(event_or_ts):
    ts = getattr(event_or_ts, "timestamp_ms", event_or_ts)
    return ts // MINUTE_MS * MINUTE_MS


# --- ingestion ----------------------------------------------------------------

def test_ingest_writes_event_stream_and_metrics(
    r, store, model, version, make_event
):
    event = make_event("error", latency_ms=400)

    assert store.ingest_event(event) is True

    vid, minute = version.version_id, bucket(event)
    assert r.hgetall(f"event:{event.request_id}")["error_type"] == "timeout"
    assert r.xlen(f"events:{vid}") == 1
    assert r.hgetall(f"metrics:{vid}:{minute}") == {
        "total": "1", "errors": "1", "latency_sum_ms": "400",
    }
    assert r.exists(f"latency:{vid}:{minute}")  # t-digest of the minute
    for marker in (f"request-used:{event.request_id}",
                   f"model-used:{model.model_id}",
                   f"version-used:{vid}"):
        assert r.ttl(marker) == -1  # exists and never expires


def test_duplicate_request_is_rejected_without_side_effects(
    r, store, version, make_event
):
    first = make_event()
    store.ingest_event(first)

    retry = make_event(request_id=first.request_id, latency_ms=999)
    assert store.ingest_event(retry) is False

    assert r.xlen(f"events:{version.version_id}") == 1
    assert r.hget(f"metrics:{version.version_id}:{bucket(first)}", "total") == "1"
    assert store.get_event(first.request_id) == first


@pytest.mark.parametrize(
    "problem", ["missing-version", "foreign-version", "archived-version"]
)
def test_invalid_event_is_rejected_without_partial_state(
    r, registry, store, uid, model, add_version, make_event, problem
):
    if problem == "missing-version":
        event = make_event(version_id=f"{uid}-ghost")
    elif problem == "foreign-version":
        other = ModelCreate(model_id=f"{uid}-other", name="o", description="")
        assert registry.create_model(other)
        foreign = add_version(other.model_id, "foreign")
        event = make_event(version_id=foreign.version_id)
    else:
        v = add_version(model.model_id, "old")
        registry.archive_version(v.version_id)
        event = make_event(v=v)

    with pytest.raises(ValueError):
        store.ingest_event(event)

    assert not r.exists(f"event:{event.request_id}")
    assert not r.exists(f"request-used:{event.request_id}")
    assert not r.exists(f"events:{event.version_id}")
    assert not list(r.scan_iter(match=f"metrics:{event.version_id}:*"))


@pytest.mark.parametrize("offset_ms", [-DAY_MS - 1, 2 * MINUTE_MS],
                         ids=["older-than-24h", "too-far-in-future"])
def test_event_outside_timestamp_window_is_rejected(
    r, store, version, make_event, now, offset_ms
):
    event = make_event(timestamp_ms=now + offset_ms)

    with pytest.raises(ValueError, match="timestamp"):
        store.ingest_event(event)

    assert not r.exists(f"event:{event.request_id}")
    assert not list(r.scan_iter(match=f"metrics:{version.version_id}:*"))


# --- queries ------------------------------------------------------------------

def test_get_event_and_latest_events(store, version, make_event):
    events = [make_event() for _ in range(5)]
    for e in events:
        store.ingest_event(e)

    assert store.get_event(events[0].request_id) == events[0]
    assert store.get_event("no-such-request") is None
    assert store.get_latest_events(version.version_id, limit=3) == events[::-1][:3]
    assert store.get_latest_events("no-such-version") == []


@pytest.mark.usefixtures("search_index")
def test_filter_events_by_time_status_and_latency(
    store, model, add_version, make_event, now
):
    # Hyphenated IDs, as in the real data ("conv-v1"), with a decoy whose ID
    # extends this one: "-" must be escaped in the Search query.
    v = add_version(model.model_id, "x-v1.0")
    decoy = add_version(model.model_id, "x-v1.0-canary")

    t = now - 10 * MINUTE_MS
    match_old = make_event("error", v=v, timestamp_ms=t, latency_ms=1500)
    match_new = make_event("error", v=v, timestamp_ms=t + 2000, latency_ms=1000)
    for e in (
        match_old, match_new,
        make_event("success", v=v, timestamp_ms=t + 1000, latency_ms=1500),
        make_event("error", v=v, timestamp_ms=t + 1000, latency_ms=999),
        make_event("error", v=v, timestamp_ms=t - 1, latency_ms=1500),
        make_event("error", v=decoy, timestamp_ms=t + 1000, latency_ms=1500),
    ):
        store.ingest_event(e)

    found = store.filter_events(v.version_id, t, t + 5000,
                                status="error", min_latency_ms=1000)

    assert found == [match_new, match_old]  # newest first
    assert store.filter_events(v.version_id, t, t + 5000, status="error",
                               min_latency_ms=1000, limit=1) == [match_new]


@pytest.mark.usefixtures("search_index")
def test_search_errors_by_keyword(store, uid, model, version, add_version,
                                  make_event):
    keyword = uid.replace("-", "")  # unique word, isolates this test
    other = add_version(model.model_id, "v2")
    hit = make_event("error", error_message=f"gateway {keyword} failure")
    elsewhere = make_event("error", v=other, error_message=f"{keyword} too")
    for e in (
        hit, elsewhere,
        make_event("error", error_message="rate limit exceeded"),
        make_event("success", error_message=f"{keyword} warning only"),
    ):
        store.ingest_event(e)

    assert store.search_errors(keyword, version_id=version.version_id) == [hit]
    assert len(store.search_errors(keyword)) == 2  # success event excluded


# --- metrics ------------------------------------------------------------------

def test_get_metrics(store, version, make_event, now):
    for status, latency in [("success", 100), ("success", 200),
                            ("success", 300), ("error", 1400)]:
        store.ingest_event(make_event(status, latency_ms=latency))

    metrics = store.get_metrics(version.version_id, 5, end_ms=now)

    assert metrics == {
        "request_count": 4,
        "error_count": 1,
        "error_rate": 0.25,
        "average_latency_ms": 500.0,
        "throughput_rps": 4 / 300,
        # t-digest percentiles of [100, 200, 300, 1400]: with this few
        # samples the digest returns sample values (no interpolation).
        "p50_latency_ms": pytest.approx(300.0),
        "p95_latency_ms": pytest.approx(1400.0),
        "p99_latency_ms": pytest.approx(1400.0),
    }
    with pytest.raises(ValueError, match="window"):
        store.get_metrics(version.version_id, 10)


def test_metrics_window_uses_event_time(r, store, version, make_event, now):
    # Counters only: one request in the buckets 0, 4, 5, 14, 15, 59 and 60
    # minutes before the current one.
    end = bucket(now)
    for minutes_ago in (0, 4, 5, 14, 15, 59, 60):
        r.hset(f"metrics:{version.version_id}:{end - minutes_ago * MINUTE_MS}",
               mapping={"total": 1, "latency_sum_ms": 10})

    counts = {w: store.get_metrics(version.version_id, w)["request_count"]
              for w in (5, 15, 60)}
    assert counts == {5: 2, 15: 4, 60: 6}

    # An event ingested now but timestamped 10 minutes ago counts in its own
    # minute: in the 15-minute window, not in the 5-minute one.
    late = make_event(timestamp_ms=now - 10 * MINUTE_MS)
    store.ingest_event(late)
    assert store.get_metrics(version.version_id, 5)["request_count"] == 2
    assert store.get_metrics(version.version_id, 15)["request_count"] == 5


def test_metrics_distinguish_idle_and_unknown_versions(
    store, model, add_version, now
):
    idle = add_version(model.model_id, "idle")

    assert store.get_metrics(idle.version_id, 5, end_ms=now) == {
        "request_count": 0, "error_count": 0, "error_rate": 0.0,
        "average_latency_ms": None, "throughput_rps": 0.0,
        "p50_latency_ms": None, "p95_latency_ms": None,
        "p99_latency_ms": None,
    }
    with pytest.raises(ValueError, match="Version does not exist"):
        store.get_metrics("no-such-version", 5, end_ms=now)


def test_compare_versions(store, model, version, add_version, make_event):
    v2 = add_version(model.model_id, "v2")
    store.ingest_event(make_event(latency_ms=100))
    store.ingest_event(make_event(v=v2, latency_ms=300))
    store.ingest_event(make_event("error", v=v2, latency_ms=500))

    result = store.compare_versions(version.version_id, v2.version_id)

    a, b = result["version_a"], result["version_b"]
    assert (a["id"], b["id"]) == (version.version_id, v2.version_id)
    assert a["metrics"]["request_count"] == 1
    assert b["metrics"]["request_count"] == 2
    assert b["metrics"]["error_rate"] == 0.5
    assert b["metrics"]["average_latency_ms"] == 400.0
    with pytest.raises(ValueError, match="Version does not exist"):
        store.compare_versions(version.version_id, "no-such-version")


# --- retention ----------------------------------------------------------------

def test_retention(r, store, version, make_event):
    event = make_event()
    store.ingest_event(event)
    vid, minute = version.version_id, bucket(event)

    # Raw event: 24 h. Counters: 7 days after their minute. t-digests:
    # 24 h after their minute. Registry metadata: forever.
    assert 86_390 <= r.ttl(f"event:{event.request_id}") <= 86_400
    assert r.expiretime(f"metrics:{vid}:{minute}") == minute // 1000 + 7 * 86_400 + 60
    assert r.expiretime(f"latency:{vid}:{minute}") == (
        minute // 1000 + DIGEST_RETENTION_S + 60
    )
    assert r.ttl(f"version:{vid}") == -1

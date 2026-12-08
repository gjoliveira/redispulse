"""Benchmark 4 — Computing *all* window metrics inside Redis (Q9, §5.6).

Goal: have Redis compute every monitoring metric — request count, error
count/rate, average latency, throughput and p50/p95/p99 latency — and pick
the better of two designs by measurement. Option letters follow
docs/m2/a4-redis-design.md §5.6.

  * Option B (§5.6) — on demand: one FT.AGGREGATE over the window's raw events
    (COUNT, SUM of an is_error flag, AVG and QUANTILE reducers, APPLY for the
    rates). Nothing extra is maintained at write time.

  * Option C (§5.6) — pre-aggregated: per-minute counter Hashes (as today) plus a
    per-minute t-digest of latencies, combined by a Redis Function that sums
    the buckets and merges the digests server-side. Each write pays a little
    more (TDIGEST.ADD).

  * Baseline, option A (§5.6) — the application before this change: per-minute Hashes summed in Python,
    and exact percentiles from FT.SEARCH + sort in Python.

Three measurements:

  1. Read cost of the full metric set vs events in the (60-minute) window.
  2. Write cost per event of what each design must maintain.
  3. Accuracy of B's and C's percentiles against the exact values.

    python -m experiments.benchmark_redis_metrics --sizes 1000 10000 50000
"""

import argparse
import itertools
import math
import random

from redis.commands.search.query import Query
from redis.exceptions import ResponseError

from app.redis_events import METRICS_RETENTION_S
from experiments import common

MODEL = "bench-model"
VERSION = "bench-v1"
WINDOW_MINUTES = 60
QUANTILES = (("p50", 0.50), ("p95", 0.95), ("p99", 0.99))

TIMEOUT_MS = 5000.0


def metrics_key(minute: int) -> str:
    return f"metrics:{VERSION}:{minute}"


def digest_key(minute: int) -> str:
    return f"latency:{VERSION}:{minute}"


# --- Option C: Redis Function library ---------------------------------------

FUNCTION_LIBRARY = r"""#!lua name=redispulse_metrics

-- Add one latency to a minute's t-digest (created on first use) and keep it
-- for as long as the minute's counter bucket.
-- KEYS[1] = digest key; ARGV[1] = latency_ms, ARGV[2] = expire-at (unix s)
local function record_latency(keys, args)
  if redis.call('EXISTS', keys[1]) == 0 then
    redis.call('TDIGEST.CREATE', keys[1])
  end
  redis.call('TDIGEST.ADD', keys[1], args[1])
  redis.call('EXPIREAT', keys[1], args[2])
  return 1
end

-- All window metrics, computed in Redis.
-- KEYS = n counter Hashes, then n digests, then 1 scratch key
-- ARGV[1] = n (minutes), ARGV[2] = window length in seconds
local function window_metrics(keys, args)
  local n = tonumber(args[1])
  local window_s = tonumber(args[2])
  local total, errors, latency_sum = 0, 0, 0
  local digests = {}

  for i = 1, n do
    local b = redis.call('HMGET', keys[i], 'total', 'errors', 'latency_sum_ms')
    total = total + (tonumber(b[1]) or 0)
    errors = errors + (tonumber(b[2]) or 0)
    latency_sum = latency_sum + (tonumber(b[3]) or 0)
    if redis.call('EXISTS', keys[n + i]) == 1 then
      digests[#digests + 1] = keys[n + i]
    end
  end

  -- Floats are returned as strings: Lua numbers become integers in replies.
  local out = {
    'request_count', tostring(total),
    'error_count', tostring(errors),
    'error_rate', tostring(total > 0 and errors / total or 0),
    'average_latency_ms', total > 0 and tostring(latency_sum / total) or '',
    'throughput_rps', tostring(total / window_s),
  }

  if #digests > 0 then
    local scratch = keys[2 * n + 1]
    redis.call('TDIGEST.MERGE', scratch, #digests, unpack(digests))
    local q = redis.call('TDIGEST.QUANTILE', scratch, '0.5', '0.95', '0.99')
    redis.call('DEL', scratch)
    for i, name in ipairs({'p50_latency_ms', 'p95_latency_ms', 'p99_latency_ms'}) do
      out[#out + 1] = name
      out[#out + 1] = tostring(q[i])
    end
  end

  return out
end

redis.register_function('record_latency', record_latency)
redis.register_function('window_metrics', window_metrics)
"""


def load_functions(client) -> None:
    client.execute_command("FUNCTION", "LOAD", "REPLACE", FUNCTION_LIBRARY)


# --- seeding ------------------------------------------------------------------

def realistic_latency(rng: random.Random) -> tuple[float, bool]:
    """A latency mix shaped like the simulator's: mostly generations
    (right-skewed), a few fast rejections, and a tail clipped at the timeout."""
    r = rng.random()
    if r < 0.03:                                    # rejected at the gateway
        return round(rng.uniform(5, 30), 2), True
    latency = rng.lognormvariate(math.log(800), 0.6)
    if latency > TIMEOUT_MS:                        # timed out
        return TIMEOUT_MS, True
    return round(latency, 2), False


def seed(client, n: int, end_ms: int, seed_value: int = 42) -> list[tuple]:
    """Create ``n`` events spread across the last WINDOW_MINUTES minutes, with
    the structures both options read: indexed event Hashes, the version
    Stream, per-minute counter Hashes and per-minute t-digests.

    Returns (timestamp_ms, latency_ms, is_error) for every event, so exact
    reference values can be computed.
    """
    client.hset(f"version:{VERSION}", mapping={
        "version_id": VERSION, "model_id": MODEL, "version_label": "bench",
        "created_at_ms": 0, "status": "active",
    })

    rng = random.Random(seed_value)
    span = WINDOW_MINUTES * common.MINUTE_MS
    denom = max(n - 1, 1)
    events = []
    per_minute: dict[int, list[float]] = {}

    pipe = client.pipeline(transaction=False)
    for i in range(n):
        ts = end_ms - span + (span * i) // denom
        minute = (ts // common.MINUTE_MS) * common.MINUTE_MS
        latency, is_error = realistic_latency(rng)
        rid = f"{VERSION}-{i:06d}"
        fields = {
            "request_id": rid, "model_id": MODEL, "version_id": VERSION,
            "timestamp_ms": ts, "input_tokens": 100, "output_tokens": 50,
            "latency_ms": latency, "status": "error" if is_error else "success",
        }
        pipe.hset(f"event:{rid}", mapping=fields)
        pipe.xadd(f"events:{VERSION}", fields)
        pipe.hincrby(metrics_key(minute), "total", 1)
        pipe.hincrbyfloat(metrics_key(minute), "latency_sum_ms", latency)
        if is_error:
            pipe.hincrby(metrics_key(minute), "errors", 1)
        per_minute.setdefault(minute, []).append(latency)
        events.append((ts, latency, is_error))
        if (i + 1) % 5000 == 0:
            pipe.execute()
            pipe = client.pipeline(transaction=False)
    pipe.execute()

    # Bulk-build the per-minute digests (same content as per-event adds).
    pipe = client.pipeline(transaction=False)
    for minute, values in per_minute.items():
        pipe.execute_command("TDIGEST.CREATE", digest_key(minute))
        for chunk in range(0, len(values), 1000):
            pipe.execute_command("TDIGEST.ADD", digest_key(minute),
                                 *values[chunk:chunk + 1000])
    pipe.execute()

    return events


# --- readers (each returns the full metric set) -------------------------------

def aggregate_reader(client, start_ms, end_ms):
    """Option B: everything in one FT.AGGREGATE over the raw events."""
    window_s = WINDOW_MINUTES * 60
    args = [
        common.INDEX,
        f"@version_id:{{{common.escape_tag(VERSION)}}} "
        f"@timestamp_ms:[{start_ms} {end_ms}]",
        "LOAD", "2", "@status", "@latency_ms",
        "APPLY", "@status == 'error'", "AS", "is_error",
        "GROUPBY", "0",
        "REDUCE", "COUNT", "0", "AS", "request_count",
        "REDUCE", "SUM", "1", "@is_error", "AS", "error_count",
        "REDUCE", "AVG", "1", "@latency_ms", "AS", "average_latency_ms",
        "REDUCE", "QUANTILE", "2", "@latency_ms", "0.5", "AS", "p50_latency_ms",
        "REDUCE", "QUANTILE", "2", "@latency_ms", "0.95", "AS", "p95_latency_ms",
        "REDUCE", "QUANTILE", "2", "@latency_ms", "0.99", "AS", "p99_latency_ms",
        "APPLY", "@error_count / @request_count", "AS", "error_rate",
        "APPLY", f"@request_count / {window_s}", "AS", "throughput_rps",
        "DIALECT", "2",
    ]

    def read():
        reply = client.execute_command("FT.AGGREGATE", *args)
        # RESP3 dict or RESP2 list, depending on the client protocol.
        if isinstance(reply, dict):
            return reply["results"][0]["extra_attributes"]
        row = reply[1]
        return dict(zip(row[::2], row[1::2]))
    return read


def tdigest_reader(client, current_minute):
    """Option C: counters + t-digests, combined by a Redis Function."""
    minutes = [current_minute - i * common.MINUTE_MS for i in range(WINDOW_MINUTES)]
    keys = (
        [metrics_key(m) for m in minutes]
        + [digest_key(m) for m in minutes]
        + [f"scratch:{VERSION}"]
    )

    def read():
        reply = client.execute_command(
            "FCALL", "window_metrics", len(keys), *keys,
            WINDOW_MINUTES, WINDOW_MINUTES * 60,
        )
        return dict(zip(reply[::2], reply[1::2]))
    return read


def baseline_reader(client, current_minute, start_ms, end_ms):
    """Option A (baseline): sum buckets in Python + FT.SEARCH percentiles in Python."""
    keys = [metrics_key(current_minute - i * common.MINUTE_MS)
            for i in range(WINDOW_MINUTES)]

    def read():
        pipe = client.pipeline()
        for key in keys:
            pipe.hgetall(key)
        buckets = pipe.execute()
        total = sum(int(b.get("total", 0)) for b in buckets)
        query = (
            Query(f"@version_id:{{{common.escape_tag(VERSION)}}} "
                  f"@timestamp_ms:[{start_ms} {end_ms}]")
            .return_fields("latency_ms")
            .paging(0, total)
            .dialect(2)
        )
        values = sorted(float(d.latency_ms) for d in client.ft(common.INDEX).search(query).docs)
        return {name: common._percentile(values, q) for name, q in QUANTILES}
    return read


# --- writers (per-event cost of what each design maintains) -------------------

def _fields(rid, ts, latency):
    return {
        "request_id": rid, "model_id": MODEL, "version_id": VERSION,
        "timestamp_ms": ts, "input_tokens": 100, "output_tokens": 50,
        "latency_ms": latency, "status": "success",
    }


def writer(client, counter, kind: str):
    """kind: 'event_only' (option B needs nothing more), 'counters' (option A),
    'tdigest' (option C: counters + digest)."""
    def write():
        i = next(counter)
        ts = common.now_ms() - 1000
        minute = (ts // common.MINUTE_MS) * common.MINUTE_MS
        expire_at = minute // 1000 + METRICS_RETENTION_S + 60
        latency = 250.0 + (i % 100)
        rid = f"{VERSION}-w{kind}-{i}"
        pipe = client.pipeline()
        pipe.hset(f"event:{rid}", mapping=_fields(rid, ts, latency))
        pipe.xadd(f"events:{VERSION}", _fields(rid, ts, latency))
        if kind in ("counters", "tdigest"):
            pipe.hincrby(metrics_key(minute), "total", 1)
            pipe.hincrbyfloat(metrics_key(minute), "latency_sum_ms", latency)
            pipe.expireat(metrics_key(minute), expire_at)
        if kind == "tdigest":
            pipe.execute_command("FCALL", "record_latency", 1,
                                 digest_key(minute), latency, expire_at)
        pipe.execute()
    return write


# --- accuracy -----------------------------------------------------------------

def exact_metrics(events, start_ms, end_ms) -> dict:
    window = [(lat, err) for ts, lat, err in events if start_ms <= ts <= end_ms]
    latencies = [lat for lat, _ in window]
    total = len(window)
    errors = sum(1 for _, err in window if err)
    out = {
        "request_count": total,
        "error_count": errors,
        "average_latency_ms": sum(latencies) / total,
    }
    for name, q in QUANTILES:
        out[f"{name}_latency_ms"] = common._percentile(latencies, q)
    return out


def relative_error(estimate, exact) -> float:
    return round(abs(float(estimate) - exact) / exact * 100, 2) if exact else 0.0


# --- main ---------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=common.DEFAULT_URL)
    parser.add_argument("--sizes", type=int, nargs="+", default=[1000, 10000, 50000],
                        help="events inside the window")
    parser.add_argument("--reps", type=int, default=200)
    parser.add_argument("--warmup", type=int, default=20)
    parser.add_argument("--write-base", type=int, default=10000,
                        help="events pre-loaded for the write measurement")
    parser.add_argument("--write-reps", type=int, default=500)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    client = common.connect(args.url, args.force)
    read_rows, accuracy_rows = [], []

    # 1 + 3. Read cost and accuracy, per window size ------------------------
    for n in args.sizes:
        print(f"[redis-metrics] N={n}: seeding...", flush=True)
        client.flushdb()
        load_functions(client)
        common.ensure_index(client)
        end = common.now_ms()
        events = seed(client, n, end)
        common.wait_for_index(client, expected_docs=n)

        current_minute = (end // common.MINUTE_MS) * common.MINUTE_MS
        start_ms = current_minute - (WINDOW_MINUTES - 1) * common.MINUTE_MS
        end_ms = current_minute + common.MINUTE_MS - 1

        read_agg = aggregate_reader(client, start_ms, end_ms)
        read_td = tdigest_reader(client, current_minute)
        read_base = baseline_reader(client, current_minute, start_ms, end_ms)

        print(f"[redis-metrics] N={n}: measuring reads...", flush=True)
        row = {"n": n}
        for name, fn in (("aggregate", read_agg), ("tdigest", read_td), ("baseline", read_base)):
            try:
                row[name] = common.summarize(common.measure(fn, args.reps, args.warmup))
            except ResponseError as exc:
                row[name] = {"error": str(exc)}
        read_rows.append(row)

        exact = exact_metrics(events, start_ms, end_ms)
        acc = {"n": n, "exact": exact, "aggregate": {}, "tdigest": {}}
        for opt, result in (("aggregate", read_agg()), ("tdigest", read_td())):
            acc[opt]["request_count_matches"] = int(float(result["request_count"])) == exact["request_count"]
            acc[opt]["error_count_matches"] = int(float(result["error_count"])) == exact["error_count"]
            acc[opt]["average_latency_err_pct"] = relative_error(
                result["average_latency_ms"], exact["average_latency_ms"])
            for name, _ in QUANTILES:
                key = f"{name}_latency_ms"
                acc[opt][f"{name}_value"] = round(float(result[key]), 2)
                acc[opt][f"{name}_err_pct"] = relative_error(result[key], exact[key])
        accuracy_rows.append(acc)

    # 2. Write cost ------------------------------------------------------------
    print(f"[redis-metrics] writes: seeding base of {args.write_base}...", flush=True)
    client.flushdb()
    load_functions(client)
    common.ensure_index(client)
    seed(client, args.write_base, common.now_ms())
    common.wait_for_index(client, expected_docs=args.write_base)

    print("[redis-metrics] measuring writes...", flush=True)
    counter = itertools.count()
    write_results = {
        kind: common.summarize(common.measure(
            writer(client, counter, kind), args.write_reps, args.warmup))
        for kind in ("event_only", "counters", "tdigest")
    }

    # Output -------------------------------------------------------------------
    payload = {
        "benchmark": "redis_metrics",
        "description": "All window metrics in Redis: FT.AGGREGATE (5.6 B) vs "
                       "counters + t-digest + Redis Function (5.6 C)",
        "window_minutes": WINDOW_MINUTES,
        "env": common.env_info(client, args.reps, args.warmup),
        "reads": read_rows,
        "writes": {"base_events": args.write_base, "results": write_results},
        "accuracy": accuracy_rows,
    }
    path = common.save_json("redis_metrics", payload)

    def cell(r, key):
        return r[key].get("median_us", "error") if "error" not in r[key] else "error"

    print("\nReads — full metric set, 60-minute window (median µs)\n")
    print(common.markdown_table(
        ["Events in window", "B: FT.AGGREGATE", "C: t-digest + Function", "A: FT.SEARCH + Python (baseline)"],
        [[r["n"], cell(r, "aggregate"), cell(r, "tdigest"), cell(r, "baseline")] for r in read_rows],
    ))
    for r in read_rows:
        for key in ("aggregate", "tdigest", "baseline"):
            if "error" in r[key]:
                print(f"  N={r['n']} {key} failed: {r[key]['error']}")

    print("\nWrites — per event (µs)\n")
    print(common.markdown_table(
        ["Write path", "Median", "p95"],
        [[{"event_only": "B: event only", "counters": "A: + counters",
           "tdigest": "C: + counters + t-digest"}[k], v["median_us"], v["p95_us"]]
         for k, v in write_results.items()],
    ))

    print("\nAccuracy — relative error vs exact (%)\n")
    print(common.markdown_table(
        ["Events", "Option", "counts exact", "avg", "p50", "p95", "p99"],
        [[a["n"], opt,
          a[opt]["request_count_matches"] and a[opt]["error_count_matches"],
          a[opt]["average_latency_err_pct"], a[opt]["p50_err_pct"],
          a[opt]["p95_err_pct"], a[opt]["p99_err_pct"]]
         for a in accuracy_rows for opt in ("aggregate", "tdigest")],
    ))
    print(f"\nSaved {path}")


if __name__ == "__main__":
    main()

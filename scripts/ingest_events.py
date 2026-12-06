"""Generate simulated inference events and store them in Redis.

Each run gets its own run ID, used as a request-ID prefix, so repeated
runs never collide with request IDs that Redis has already accepted.
Run ``python -m scripts.init_db`` first.

    python -m scripts.ingest_events                      # 1000 per workload
    python -m scripts.ingest_events --limit 20000        # full traces
    python -m scripts.ingest_events --workload code --run-id demo1
"""

import argparse
import os
import uuid
from collections import Counter

import redis

from app.redis_events import RedisEventStore
from simulator.common import TRACE_FILES
from simulator.batch_mode_generator import generate_batch_events


def ingest(store: RedisEventStore, events) -> Counter:
    """Ingest events one by one; count accepted, duplicate and rejected."""
    stats = Counter()

    for event in events:
        try:
            if store.ingest_event(event):
                stats["accepted"] += 1
            else:
                stats["duplicate"] += 1
        except ValueError as exc:
            stats[f"rejected ({exc})"] += 1

    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--limit", type=int, default=1000,
                        help="trace requests per workload (default 1000)")
    parser.add_argument("--workload", choices=list(TRACE_FILES),
                        help="only this workload (default: all)")
    parser.add_argument("--run-id", default=uuid.uuid4().hex[:8],
                        help="request-ID prefix (default: random)")
    args = parser.parse_args()

    client = redis.Redis.from_url(
        os.getenv("REDIS_URL", "redis://localhost:6379"),
        decode_responses=True,
    )
    store = RedisEventStore(client)
    workloads = [args.workload] if args.workload else list(TRACE_FILES)

    print(f"Run ID: {args.run_id}")

    for workload in workloads:
        events = generate_batch_events(workload, limit=args.limit,
                                 run_id=args.run_id)
        stats = ingest(store, events)
        summary = ", ".join(f"{n} {k}" for k, n in stats.items())
        print(f"{workload}: {len(events)} generated -> {summary}")


if __name__ == "__main__":
    main()

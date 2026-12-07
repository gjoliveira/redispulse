
"""Generate simulated inference events and ingest them into Redis.

Usage:
    python -m scripts.ingest_events
        [--mode {live,batch}]
        [--workload {conversation,code}]
        [--limit N]
        [--run-id RUN_ID]

Defaults:
    --mode: live
    --workload: all workloads
    --limit: 1000 requests per workload
    --run-id: randomly generated
"""

import argparse
import math
import os
import time
import uuid

from collections import Counter
from queue import Queue
from threading import Thread

import redis

from app.redis_events import RedisEventStore
from app.schemas import InferenceEvent
from app.utils.time import now_ms

from simulator.common import TRACE_FILES
from simulator.batch_mode_generator import generate_batch_events
from simulator.live_mode_generator import (
    ReplayEvent,
    generate_live_events,
)

def wait_until(target: float) -> None:
    spin_threshold = 0.005  # 5 ms

    remaining = target - time.monotonic()

    if remaining > spin_threshold:
        time.sleep(remaining - spin_threshold)

    while time.monotonic() < target:
        pass

def ingest(
    store: RedisEventStore,
    events,
) -> Counter:
    """Ingest inference events into Redis and collect statistics."""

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


def replay_events(events: list[ReplayEvent], speed: float = 1.0):
    """Generate inference events using a common temporal reference."""

    start_epoch_ms = time.time_ns() / 1_000_000
    start_monotonic = time.monotonic()

    for replay_event in events:
        target = start_monotonic + replay_event.offset_ms / (1000 * speed)

        wait_until(target)

        elapsed_ms = (time.monotonic() - start_monotonic) * 1000

        # timestamp_ms = int(start_epoch_ms + elapsed_ms)
        timestamp_ms = round(start_epoch_ms + elapsed_ms)

        yield InferenceEvent(
            timestamp_ms=timestamp_ms,
            **replay_event.event_data,
        )


def produce_events(
    events: list[ReplayEvent],
    event_queue: Queue,
    speed: float = 1.0,
) -> None:
    """Replay events independently of Redis ingestion.

    Steps:
        1. Replay events according to their temporal offsets.
        2. Assign timestamps at their actual generation time.
        3. Place generated events in the queue.
        4. Signal the end of the replay.
    """

    try:
        for event in replay_events(events, speed=speed):
            event_queue.put(event)

    finally:
        event_queue.put(None)


def consume_events(event_queue: Queue):
    """Retrieve events from the queue until the replay finishes."""

    while True:
        event = event_queue.get()

        if event is None:
            break

        yield event


def run_batch_mode(
    store: RedisEventStore,
    workloads: list[str],
    limit: int,
    run_id: str,
) -> None:
    """Generate and ingest historical events without waiting."""

    for workload in workloads:
        events = generate_batch_events(
            workload=workload,
            limit=limit,
            run_id=run_id,
        )

        stats = ingest(
            store=store,
            events=events,
        )

        summary = ", ".join(
            f"{n} {k}" for k, n in stats.items()
        )

        print(
            f"{workload}: {len(events)} generated -> {summary}"
        )


def run_live_mode(
    store: RedisEventStore,
    workloads: list[str],
    limit: int,
    run_id: str,
    speed: float = 1.0,
) -> None:
    """Replay workloads independently of Redis ingestion.

    Steps:
        1. Generate replay events for each workload.
        2. Merge and sort events by temporal offset.
        3. Create a thread-safe event queue.
        4. Start an independent producer thread.
        5. Consume and ingest events in the main thread.
        6. Wait for the producer to finish.
        7. Report ingestion statistics.
    """

    if not math.isfinite(speed) or speed <= 0:
        raise ValueError("Speed must be positive and finite")

    events = generate_live_events(
        workloads=workloads,
        limit=limit,
        run_id=run_id,
    )

    if not events:
        print("No events available for replay.")
        return

    duration_s = events[-1].offset_ms / (1000 * speed)

    print(f"Events to replay: {len(events)}")
    print(f"Expected duration: {duration_s:.2f} seconds")
    print(f"Replay speed: {speed}x")
    print("Starting live replay...", flush=True)

    event_queue = Queue()

    producer = Thread(
        target=produce_events,
        kwargs={
            "events": events,
            "event_queue": event_queue,
            "speed": speed,
        },
        name="live-replay-producer",
        daemon=True,
    )

    producer.start()

    stats = ingest(
        store=store,
        events=consume_events(event_queue),
    )

    producer.join()

    if sum(stats.values()) != len(events):
        raise RuntimeError(
            "Live replay finished without processing all events"
        )

    summary = ", ".join(
        f"{n} {k}" for k, n in stats.items()
    )

    print(f"Live replay completed -> {summary}")


def main():
    parser = argparse.ArgumentParser(
        description=__doc__.strip().splitlines()[0]
    )

    parser.add_argument(
        "--mode",
        choices=["batch", "live"],
        default="live",
        help="ingestion mode (default: live)",
    )

    parser.add_argument(
        "--limit",
        type=int,
        default=1000,
        help="trace requests per workload (default: 1000)",
    )

    parser.add_argument(
        "--workload",
        choices=list(TRACE_FILES),
        help="only this workload (default: all)",
    )

    parser.add_argument(
        "--run-id",
        default=uuid.uuid4().hex[:8],
        help="request-ID prefix (default: random)",
    )

    parser.add_argument(
        "--speed",
        type=float,
        default=1.0,
        help="Live replay speed multiplier (default: 1.0)",
)

    args = parser.parse_args()

    if not math.isfinite(args.speed) or args.speed <= 0:
        parser.error("--speed must be positive and finite")

    if args.mode == "batch" and args.speed != 1.0:
        parser.error("--speed is only supported in live mode")

    client = redis.Redis.from_url(
        os.getenv("REDIS_URL", "redis://localhost:6379"),
        decode_responses=True,
    )

    store = RedisEventStore(client)

    workloads = (
        [args.workload]
        if args.workload
        else list(TRACE_FILES)
    )

    print(f"Run ID: {args.run_id}")
    print(f"Mode: {args.mode}")
    print(f"Workloads: {', '.join(workloads)}")

    if args.mode == "batch":
        run_batch_mode(
            store=store,
            workloads=workloads,
            limit=args.limit,
            run_id=args.run_id,
        )

    else:
        run_live_mode(
            store=store,
            workloads=workloads,
            limit=args.limit,
            run_id=args.run_id,
            speed=args.speed,
        )


if __name__ == "__main__":
    main()
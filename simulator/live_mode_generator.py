from dataclasses import dataclass

from app.redis_registry import RedisRegistry

from simulator.common import (
    load_workload,
    simulate_requests,
)


@dataclass
class ReplayEvent:
    """Simulated event prepared for live replay"""

    offset_ms: float 
    event_data: dict


def generate_live_events(
    workloads: list[str],
    registry: RedisRegistry,
    limit: int = 10,
    seed: int = 42,
    run_id: str | None = None,
) -> list[ReplayEvent]:
    """
    Prepare simulated inference events for live replay
    
    How it works: 
        1. Load requests from Azure traces and associated model versions from Redis.
        2. Return an empty list if no requests are available.
        3. Set the earliest request timestamp across all selected workloads as the global temporal reference.
        4. For each request:
            a. Generate simulated inference data using the shared simulation logic.
            b. Calculate the temporal offset relative to the global reference in milliseconds.
            c. Create a ReplayEvent.
        5. Sort all ReplayEvents by their temporal offsets.
        6. Return the sorted list of ReplayEvent objects.

    Note:
        The original temporal intervals between requests are preserved.
        Final timestamps and execution delays are handled during ingestion, not during event generation.
    
    """

    loaded_workloads = {}

    for workload in workloads:
        requests, model_id, versions = load_workload(
            workload=workload,
            registry=registry,
            limit=limit,
        )

        if requests:
            loaded_workloads[workload] = (
                requests,
                model_id,
                versions,
            )

    if not loaded_workloads:
        return []

    global_reference = min(
        requests[0].timestamp
        for requests, _, _ in loaded_workloads.values()
    )
    events = []

    for workload, (requests, model_id, versions) in loaded_workloads.items():

        for request, event_data in simulate_requests(
            requests=requests,
            model_id=model_id,
            versions=versions,
            workload=workload,
            seed=seed,
            run_id=run_id,
        ):
            offset_ms = (
                request.timestamp - global_reference
            ).total_seconds() * 1000

            event = ReplayEvent(
                offset_ms=offset_ms,
                event_data=event_data,
            )

            events.append(event)

    events.sort(key=lambda event: event.offset_ms)

    return events
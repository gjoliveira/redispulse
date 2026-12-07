from dataclasses import dataclass

from app.schemas import InferenceEvent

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
    workload: str,
    limit: int = 10,
    seed: int = 42,
    run_id: str | None = None,
) -> list[ReplayEvent]:
    """
    Prepare simulated inference events for live replay
    
    How it works: 
        1. Load requests, models and versions from Azure traces (given workload and limit)
        2. Return an empty list if no requests are available.
        3. Set the first request's timestamp as the temporal reference.
        4. For each request:
            a. Generate simulated inference data using the shared
            simulation logic (version, latency, errors, etc.).
            b. Calculate the elapsed time since the first request
            in milliseconds (offset_ms).
            c. Create a ReplayEvent containing the temporal offset
            and the simulated inference data.
        5. Return the list of ReplayEvent objects.

    Note:
        The original temporal intervals between requests are preserved.
        Final timestamps and execution delays are handled during ingestion,
        not during event generation.
    
    """

    requests, model_id, versions = load_workload(
        workload=workload,
        limit=limit,
    )

    if not requests:
        return []

    events = []

    # Temporal reference: first request in the original trace
    first_timestamp = requests[0].timestamp

    for request, event_data in simulate_requests(
        requests=requests,
        model_id=model_id,
        versions=versions,
        workload=workload,
        seed=seed,
        run_id=run_id,
    ):

        # Elapsed time since the first request, in milliseconds
        offset_ms = (
            request.timestamp - first_timestamp
        ).total_seconds() * 1000

        event = ReplayEvent(
            offset_ms=offset_ms,
            event_data=event_data,
        )

        events.append(event)

    return events
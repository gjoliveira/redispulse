from app.schemas import InferenceEvent
from app.utils.time import now_ms

from simulator.common import (
    load_workload,
    simulate_requests,
)


def generate_batch_events(
    workload: str,
    limit: int = 10,
    seed: int = 42,
    run_id: str | None = None,
) -> list[InferenceEvent]:

    """
    Generate historical inference events without waiting

    How it works:
        1. Load requests, models and versions from Azure traces (given workload and limit)
        2. Generate inference data without final timestamps
        3. Calculate historical timestamps - t_new = t_now - (t_last - t_request)
        4. Generate InferenceEvent instances with historical timestamps and event data (latency, request_id, model_id, version_id, error_type, error_message)
    """

    requests, model_id, versions = load_workload(
        workload=workload,
        limit=limit,
    )

    if not requests:
        return []

    events = []

    # Temporal reference
    reference_ms = now_ms()
    last_timestamp = requests[-1].timestamp

    for request, event_data in simulate_requests(
        requests=requests,
        model_id=model_id,
        versions=versions,
        workload=workload,
        seed=seed,
        run_id=run_id,
    ):

        # Reconstruct historical timestamp
        time_before_last = (
            last_timestamp - request.timestamp
        ).total_seconds()

        timestamp_ms = reference_ms - int(
            time_before_last * 1000
        )

        event = InferenceEvent(
            timestamp_ms=timestamp_ms,
            **event_data,
        )

        events.append(event)

    return events
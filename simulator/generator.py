
import json
import random
from datetime import datetime, timezone

from app.schemas import InferenceEvent
from simulator.trace_loader import load_trace


#NOTE : We define latency as L = (100 + input_tokens * 0.02 + output_tokens * 6) * latency_factor * random_factor

TRACE_FILES = {
    "conversation": "data/raw/AzureLLMInferenceTrace_conv.csv",
    "code": "data/raw/AzureLLMInferenceTrace_code.csv",
}

# Simulated failures (error_type, error_message), assigned in turn to
# successive failed requests. This is deterministic and draws no random
# numbers, so latencies and failure decisions do not depend on it.
ERRORS = [
    ("timeout", "Upstream timeout after 30 seconds"),
    ("rate_limit", "Rate limit exceeded for this deployment"),
    ("context_length", "Context length exceeded the token limit"),
    ("server_error", "Internal server error during generation"),
]


def generate_events(workload, limit=10, seed=42, run_id=None):
    """Simulate inference events from the Azure trace.

    ``run_id`` prefixes every request ID, so that repeated runs can be
    ingested into the same Redis (which never accepts a request ID twice).
    """
    # Load the Azure requests
    requests = load_trace(
        TRACE_FILES[workload],
        workload=workload,
        limit=limit,
    )

    # Load our simulated model registry
    with open("config/models.json") as file:
        config = json.load(file)

    model_id = f"llm-{workload}"

    versions = [
        version
        for version in config["versions"]
        if version["model_id"] == model_id
    ]

    if len(versions) != 2:
        raise ValueError("Expected two versions per model")

    rng = random.Random(seed)
    events = []
    failures = 0
    prefix = f"{run_id}-" if run_id else ""

    # Shift historical request times to the present.
    # This preserves the time gaps between requests.
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    last_timestamp = requests[-1].timestamp

    for i, request in enumerate(requests):
        version = versions[i % 2]

        # v1.1 is simulated as faster and more reliable
        is_new_version = version["version_label"] == "v1.1"

        latency_factor = 0.8 if is_new_version else 1.0
        error_probability = 0.02 if is_new_version else 0.08

        base_latency = (
            100
            + request.input_tokens * 0.02
            + request.output_tokens * 6
        )

        latency_ms = round(
            base_latency * latency_factor * rng.uniform(0.9, 1.1),
            2,
        )

        failed = rng.random() < error_probability

        if failed:
            error_type, error_message = ERRORS[failures % len(ERRORS)]
            failures += 1
        else:
            error_type = error_message = None

        time_before_last = (
            last_timestamp - request.timestamp
        ).total_seconds()

        timestamp_ms = now_ms - int(time_before_last * 1000)

        event = InferenceEvent(
            request_id=f"{prefix}{workload}-{i + 1:05d}",
            model_id=model_id,
            version_id=version["version_id"],
            timestamp_ms=timestamp_ms,
            input_tokens=request.input_tokens,
            output_tokens=request.output_tokens,
            latency_ms=latency_ms,
            status="error" if failed else "success",
            error_type=error_type,
            error_message=error_message,
        )

        events.append(event)

    return events


if __name__ == "__main__":
    for workload in TRACE_FILES:
        events = generate_events(workload, limit=5)

        print(f"\n{workload.upper()} EVENTS")

        for event in events:
            print(event.model_dump_json(indent=2))

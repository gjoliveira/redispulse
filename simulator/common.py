import json
import random

from simulator.trace_loader import TraceRequest, load_trace


# Note : We define latency as L = (100 + input_tokens * 0.02 + output_tokens * 6) * latency_factor * random_factor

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


def load_workload(workload: str, limit: int = 10):
    """
    Load trace requests and associated model versions
        - workload: str - workload name (conversation or code)
        - limit: int - number of requests to load
    
    Returns:
        - requests: list[TraceRequest] - list of TraceRequest instances
        - model_id: str - model id for the workload
        - versions: list[dict] - list of model versions for the workload
    """

    requests = load_trace(
        TRACE_FILES[workload],
        workload=workload,
        limit=limit,
    )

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

    return requests, model_id, versions

def simulate_latency(
    request: TraceRequest,
    version: dict,
    rng: random.Random,
) -> float:
    """Simulate inference latency"""

    is_new_version = version["version_label"] == "v1.1"
    latency_factor = 0.8 if is_new_version else 1.0

    base_latency = (
        100
        + request.input_tokens * 0.02
        + request.output_tokens * 6
    )

    return round(
        base_latency * latency_factor * rng.uniform(0.9, 1.1),
        2,
    )


def simulate_error(
    version: dict,
    rng: random.Random,
    failures: int,
) -> tuple[str | None, str | None]:

    """Simulate an inference failure"""

    is_new_version = version["version_label"] == "v1.1"
    error_probability = 0.02 if is_new_version else 0.08

    if rng.random() < error_probability:
        return ERRORS[failures % len(ERRORS)]

    return None, None


def simulate_requests(
    requests: list[TraceRequest],
    model_id: str,
    versions: list[dict],
    workload: str,
    seed: int = 42,
    run_id: str | None = None,
):
    """Generate simulated inference data without final timestamps"""

    rng = random.Random(seed)
    failures = 0
    prefix = f"{run_id}-" if run_id else ""

    for i, request in enumerate(requests):

        version = versions[i % 2]

        latency_ms = simulate_latency(
            request,
            version,
            rng,
        )

        error_type, error_message = simulate_error(
            version,
            rng,
            failures,
        )

        failed = error_type is not None

        if failed:
            failures += 1

        yield request, {
            "request_id": f"{prefix}{workload}-{i + 1:05d}",
            "model_id": model_id,
            "version_id": version["version_id"],
            "input_tokens": request.input_tokens,
            "output_tokens": request.output_tokens,
            "latency_ms": latency_ms,
            "status": "error" if failed else "success",
            "error_type": error_type,
            "error_message": error_message,
        }
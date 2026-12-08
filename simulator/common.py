import random
import logging
from collections import Counter

from simulator.trace_loader import TraceRequest, load_trace

from app.redis_registry import RedisRegistry
from app.schemas import ModelVersion

logger = logging.getLogger(__name__)


# Note : We define latency as L = (100 + input_tokens * 0.02 + output_tokens * 6) * latency_factor * random_factor

TRACE_FILES = {
    "conversation": "data/raw/AzureLLMInferenceTrace_conv.csv",
    "code": "data/raw/AzureLLMInferenceTrace_code.csv",
}


# Failure rules. Every failure has a cause derived from the trace, checked
# in this order (the order in which a real request meets each check):
#   1. rate_limit     - the version already accepted MAX_REQUESTS_PER_SECOND
#                       requests in the same trace second (gateway quota)
#   2. context_length - the prompt exceeds the version's context_window
#   3. timeout        - the simulated generation takes longer than TIMEOUT_MS
TIMEOUT_MS = 5000
MAX_REQUESTS_PER_SECOND = 10

RATE_LIMIT = ("rate_limit", "Rate limit exceeded for this deployment")
CONTEXT_LENGTH = ("context_length", "Context length exceeded the token limit")
TIMEOUT = ("timeout", f"Upstream timeout after {TIMEOUT_MS // 1000} seconds")

# All simulated failures as (error_type, error_message).
ERRORS = [RATE_LIMIT, CONTEXT_LENGTH, TIMEOUT]

# Latency (ms) of requests rejected before any generation happens.
REJECTION_LATENCY_MS = {
    "rate_limit": (5, 20),       # turned away at the gateway
    "context_length": (10, 30),  # prompt checked, then rejected
}


def load_workload(
    workload: str,
    registry: RedisRegistry,
    limit: int = 10,
) -> tuple[list[TraceRequest], str, list[ModelVersion]]:
    """
    Load trace requests and active model versions from Redis.

    Skip workloads associated with archived models or models
    without active versions.
    """

    model_id = f"llm-{workload}"

    model = registry.get_model(model_id)

    if model is None:
        raise ValueError(f"Model {model_id} does not exist")

    if model.status != "active":
        logger.warning(
            "Skipping workload '%s': model '%s' is archived",
            workload,
            model_id,
        )
        return [], model_id, []

    versions = sorted(
        [
            version
            for version in registry.list_versions(model_id)
            if version.status == "active"
        ],
        key=lambda version: version.version_id,
    )

    if not versions:
        logger.warning(
            "Skipping workload '%s': no active versions available",
            workload,
        )
        return [], model_id, []

    requests = load_trace(
        TRACE_FILES[workload],
        workload=workload,
        limit=limit,
    )

    return requests, model_id, versions


def simulate_latency(
    request: TraceRequest,
    version: ModelVersion,
    rng: random.Random,
) -> float:
    """Simulate the latency of a complete generation"""

    is_new_version = version.version_label == "v1.1"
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


def simulate_outcome(
    request: TraceRequest,
    version: ModelVersion,
    rng: random.Random,
    accepted_per_second: Counter,
) -> tuple[float, str | None, str | None]:
    """
    Simulate the outcome of one request

    Returns (latency_ms, error_type, error_message); the error fields are
    None on success. accepted_per_second counts, per version and trace
    second, the requests that passed the gateway (rejected ones do not use
    the quota) and is updated in place.
    """

    second = (
        version.version_id,
        request.timestamp.replace(microsecond=0),
    )

    # 1. Gateway quota
    if accepted_per_second[second] >= MAX_REQUESTS_PER_SECOND:
        return (
            round(rng.uniform(*REJECTION_LATENCY_MS["rate_limit"]), 2),
            *RATE_LIMIT,
        )

    accepted_per_second[second] += 1

    # 2. Prompt size
    if request.input_tokens > version.context_window:
        return (
            round(rng.uniform(*REJECTION_LATENCY_MS["context_length"]), 2),
            *CONTEXT_LENGTH,
        )

    # 3. Generation time: the client stops waiting at TIMEOUT_MS
    latency_ms = simulate_latency(request, version, rng)

    if latency_ms > TIMEOUT_MS:
        return float(TIMEOUT_MS), *TIMEOUT

    return latency_ms, None, None


def simulate_requests(
    requests: list[TraceRequest],
    model_id: str,
    versions: list[ModelVersion],
    workload: str,
    seed: int = 42,
    run_id: str | None = None,
):
    """Generate simulated inference data without final timestamps"""

    # One random stream per workload, so workloads are not correlated.
    rng = random.Random(f"{seed}-{workload}")
    accepted_per_second = Counter()
    prefix = f"{run_id}-" if run_id else ""

    for i, request in enumerate(requests):

        version = versions[i % len(versions)] # supports every number of active versions, not only 2. round-robin routing across all active versions

        latency_ms, error_type, error_message = simulate_outcome(
            request,
            version,
            rng,
            accepted_per_second,
        )

        failed = error_type is not None

        yield request, {
            "request_id": f"{prefix}{workload}-{i + 1:05d}",
            "model_id": model_id,
            "version_id": version.version_id,
            "input_tokens": request.input_tokens,
            "output_tokens": request.output_tokens,
            "latency_ms": latency_ms,
            "status": "error" if failed else "success",
            "error_type": error_type,
            "error_message": error_message,
        }
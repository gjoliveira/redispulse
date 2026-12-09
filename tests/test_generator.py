"""Simulated inference outcomes (simulator/common.py).

Built on synthetic trace requests and versions, so these tests need neither
Redis nor the trace files.
"""

import random
from collections import Counter
from datetime import datetime, timedelta

from app.schemas import ModelVersion
from simulator.common import (
    CONTEXT_LENGTH,
    MAX_REQUESTS_PER_SECOND,
    RATE_LIMIT,
    TIMEOUT,
    TIMEOUT_MS,
    simulate_outcome,
    simulate_requests,
)
from simulator.trace_loader import TraceRequest

T0 = datetime(2024, 5, 10, 12, 0, 0)


def version(version_id="conv-v1", label="v1.0", context_window=4096):
    return ModelVersion(
        version_id=version_id, model_id="llm-conversation",
        version_label=label, context_window=context_window, created_at_ms=0,
    )


def request(input_tokens=500, output_tokens=100, at=T0):
    return TraceRequest(timestamp=at, input_tokens=input_tokens,
                        output_tokens=output_tokens, workload="conversation")


def test_same_seed_gives_the_same_events():
    requests = [request(input_tokens=100 * i, output_tokens=50 + i,
                        at=T0 + timedelta(milliseconds=300 * i))
                for i in range(50)]
    versions = [version("conv-v1", "v1.0"), version("conv-v2", "v1.1")]

    def run(seed):
        return [event for _, event in simulate_requests(
            requests, "llm-conversation", versions, "conversation", seed=seed)]

    first = run(seed=42)
    assert first == run(seed=42)
    assert first != run(seed=7)
    # Requests alternate between the active versions.
    assert [e["version_id"] for e in first[:4]] == [
        "conv-v1", "conv-v2", "conv-v1", "conv-v2",
    ]


def test_failures_follow_the_rules():
    rng = random.Random(0)
    v = version(context_window=4096)

    def outcome(req, used=None):
        return simulate_outcome(req, v, rng, used if used is not None else Counter())

    # Success: a normal request gets its generation latency, no error.
    latency, error_type, _ = outcome(request(input_tokens=500, output_tokens=100))
    assert error_type is None and 0 < latency < TIMEOUT_MS

    # context_length: the prompt is larger than the version's context window.
    _, *error = outcome(request(input_tokens=4097))
    assert tuple(error) == CONTEXT_LENGTH

    # timeout: generation would exceed TIMEOUT_MS; the client stops waiting.
    latency, *error = outcome(request(output_tokens=2000))
    assert tuple(error) == TIMEOUT and latency == TIMEOUT_MS

    # rate_limit: a version accepts MAX_REQUESTS_PER_SECOND requests per
    # trace second; the next one in the same second is turned away...
    used = Counter()
    results = [outcome(request(), used)[1]
               for _ in range(MAX_REQUESTS_PER_SECOND + 1)]
    assert results[:-1] == [None] * MAX_REQUESTS_PER_SECOND
    assert results[-1] == RATE_LIMIT[0]
    # ...while the next second starts a fresh quota.
    assert outcome(request(at=T0 + timedelta(seconds=1)), used)[1] is None

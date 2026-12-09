"""Redis transactions under concurrency (WATCH + MULTI/EXEC).

Threads start together on a barrier; tests assert the final state and
invariants, never which thread wins.
"""

import threading
from concurrent.futures import ThreadPoolExecutor

from app.schemas import ModelCreate, ModelVersionCreate

ROUNDS = 5


def run_together(*functions):
    """Run functions in parallel; return each result or raised exception."""
    barrier = threading.Barrier(len(functions))

    def call(fn):
        barrier.wait()
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - asserted by the tests
            return exc

    with ThreadPoolExecutor(len(functions)) as pool:
        return list(pool.map(call, functions))


def test_concurrent_duplicate_ingestion_is_accepted_once(
    r, store, version, make_event
):
    event = make_event()

    results = run_together(*[lambda: store.ingest_event(event)] * 10)

    assert sorted(results) == [False] * 9 + [True]
    assert r.xlen(f"events:{version.version_id}") == 1
    minute = event.timestamp_ms // 60_000 * 60_000
    assert r.hget(f"metrics:{version.version_id}:{minute}", "total") == "1"


def test_model_deletion_vs_version_creation_leaves_no_orphans(
    r, registry, uid
):
    for i in range(ROUNDS):
        model = ModelCreate(
            model_id=f"{uid}-m{i}",
            name="m",
            description="",
        )

        assert registry.create_model(model)
        version = ModelVersionCreate(
            version_id=f"{uid}-v{i}",
            model_id=model.model_id,
            version_label="v",
            context_window=4096,
        )
        deleted, created = run_together(
            lambda: registry.delete_model(model.model_id),
            lambda: registry.create_version(version),
        )

        # Exactly one operation wins.
        if created is True:
            assert isinstance(deleted, ValueError)
            assert r.exists(f"model:{model.model_id}")
            stored_model = registry.get_model(model.model_id)
            stored_version = registry.get_version(
                version.version_id
            )
            assert stored_version is not None
            assert (
                stored_version.created_at_ms
                >= stored_model.created_at_ms
            )

        else:
            assert deleted is True
            assert isinstance(created, ValueError)
            assert not r.exists(f"model:{model.model_id}")
            assert not r.exists(f"version:{version.version_id}")


def test_version_deletion_vs_ingestion_leaves_no_orphan_events(
    r, registry, store, model, add_version, make_event
):
    for i in range(ROUNDS):
        version = add_version(model.model_id, f"race{i}")
        event = make_event(v=version)

        deleted, ingested = run_together(
            lambda: registry.delete_version(version.version_id),
            lambda: store.ingest_event(event),
        )

        if ingested is True:
            assert isinstance(deleted, ValueError)
            assert r.exists(f"version:{version.version_id}")
        else:
            assert deleted is True and isinstance(ingested, ValueError)
            assert not r.exists(f"event:{event.request_id}")
            assert not r.exists(f"events:{version.version_id}")

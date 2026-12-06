"""Initialization and ingestion scripts (scripts/)."""

import json
import time

import pytest

from app import redis_registry
from scripts.ingest_events import ingest
from scripts.init_db import initialize
from simulator.generator import ERRORS

@pytest.mark.usefixtures("search_index")
def test_initialize_is_idempotent(
    r, registry, uid, tmp_path, monkeypatch
):
    config = {
        "models": [
            {
                "model_id": f"{uid}-m",
                "name": "M",
                "description": "d",
            }
        ],
        "versions": [
            {
                "version_id": f"{uid}-v{i}",
                "model_id": f"{uid}-m",
                "version_label": f"v{i}",
            }
            for i in (1, 2)
        ],
    }
    path = tmp_path / "models.json"
    path.write_text(json.dumps(config))
    model_id = f"{uid}-m"

    # --- First initialization ---

    first_timestamp = time.time_ns() // 1_000_000
    monkeypatch.setattr(
        redis_registry,
        "now_ms",
        lambda: first_timestamp,
    )
    first = initialize(r, str(path))
    assert first == {
        "models_created": 1,
        "models_existing": 0,
        "models_reindexed": 0,
        "versions_created": 2,
        "versions_existing": 0,
    }
    original_model = registry.get_model(model_id)
    original_versions = registry.list_versions(model_id)
    assert original_model is not None
    assert len(original_versions) == 2
    # Automatically generated timestamps.
    assert original_model.created_at_ms == first_timestamp
    for version in original_versions:
        assert version.created_at_ms == first_timestamp
        assert (
            version.created_at_ms
            >= original_model.created_at_ms
        )
    # Modify existing data.
    registry.update_model(model_id, name="Renamed")

    # --- Second initialization ---

    second_timestamp = first_timestamp + 10_000
    monkeypatch.setattr(
        redis_registry,
        "now_ms",
        lambda: second_timestamp,
    )
    second = initialize(r, str(path))
    assert second == {
        "models_created": 0,
        "models_existing": 1,
        "models_reindexed": 0,
        "versions_created": 0,
        "versions_existing": 2,
    }

    stored_model = registry.get_model(model_id)
    stored_versions = registry.list_versions(model_id)
    # Existing data is never overwritten.
    assert stored_model.name == "Renamed"
    # Original model timestamp is preserved.
    assert (
        stored_model.created_at_ms
        == original_model.created_at_ms
    )
    # Existing versions remain unchanged.
    assert len(stored_versions) == 2
    assert {
        v.version_id: v.model_dump()
        for v in stored_versions
    } == {
        v.version_id: v.model_dump()
        for v in original_versions
    }
    # Search index remains available.
    assert "idx:events" in r.execute_command("FT._LIST")


@pytest.mark.usefixtures("search_index")
def test_initialize_adds_existing_models_to_models_set(
    r, registry, uid, tmp_path
):
    model_id = f"{uid}-old"
    # Simulate an existing model registered in the past.
    original_timestamp = (
        time.time_ns() // 1_000_000
    ) - 86_400_000
    # Existing Redis Hash.
    record = {
        "model_id": model_id,
        "name": "Old",
        "description": "d",
        "created_at_ms": original_timestamp,
        "status": "archived",
    }
    r.hset(f"model:{model_id}", mapping=record)
    # Bootstrap configuration without a timestamp.
    config = {
        "models": [
            {
                "model_id": model_id,
                "name": "Old",
                "description": "d",
            }
        ],
        "versions": [],
    }
    path = tmp_path / "models.json"
    path.write_text(json.dumps(config))
    # The model exists but is missing from the models Set.
    assert model_id not in [
        m.model_id for m in registry.list_models()
    ]
    result = initialize(r, str(path))
    assert result["models_created"] == 0
    assert result["models_reindexed"] == 1
    # The missing Set membership is restored.
    assert r.sismember("models", model_id)
    # The existing Hash remains completely unchanged.
    assert r.hgetall(f"model:{model_id}") == {
        k: str(v) for k, v in record.items()
    }
    stored_model = registry.get_model(model_id)
    assert stored_model.created_at_ms == original_timestamp
    assert stored_model.status == "archived"
    assert model_id in [
        m.model_id for m in registry.list_models()
    ]


def test_ingest_counts_accepted_duplicate_and_rejected(store, uid, make_event):
    event = make_event()
    stats = ingest(store, [event, make_event(), event,
                           make_event(version_id=f"{uid}-ghost")])

    assert stats == {"accepted": 2, "duplicate": 1,
                     "rejected (Invalid model or version)": 1}


@pytest.mark.usefixtures("search_index")
def test_generated_error_messages_are_searchable(store, version, make_event):
    for error_type, message in ERRORS:
        store.ingest_event(make_event("error", error_type=error_type,
                                      error_message=message))

    found = store.search_errors("rate", version_id=version.version_id)
    assert [e.error_type for e in found] == ["rate_limit"]

    # "exceeded" appears in two of the messages.
    assert len(store.search_errors("exceeded",
                                   version_id=version.version_id)) == 2

"""Database initialization script (scripts/init_db.py)."""

import json
import time

import pytest

from app import redis_registry
from scripts.init_db import initialize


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
                "context_window": 4096,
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

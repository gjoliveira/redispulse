"""Initialization and ingestion scripts (scripts/)."""

import json

import pytest

from scripts.ingest_events import ingest
from scripts.init_db import initialize
from simulator.generator import ERRORS


@pytest.mark.usefixtures("search_index")
def test_initialize_is_idempotent(r, registry, uid, tmp_path):
    config = {
        "models": [{"model_id": f"{uid}-m", "name": "M", "description": "d",
                    "created_at_ms": 0}],
        "versions": [{"version_id": f"{uid}-v{i}", "model_id": f"{uid}-m",
                      "version_label": f"v{i}", "created_at_ms": 0}
                     for i in (1, 2)],
    }
    path = tmp_path / "models.json"
    path.write_text(json.dumps(config))

    first = initialize(r, str(path))
    registry.update_model(f"{uid}-m", name="Renamed")
    second = initialize(r, str(path))

    assert first == {"models_created": 1, "models_existing": 0,
                     "models_reindexed": 0,
                     "versions_created": 2, "versions_existing": 0}
    assert second == {"models_created": 0, "models_existing": 1,
                      "models_reindexed": 0,
                      "versions_created": 0, "versions_existing": 2}
    # Existing data is never overwritten.
    assert registry.get_model(f"{uid}-m").name == "Renamed"
    assert len(registry.list_versions(f"{uid}-m")) == 2
    assert "idx:events" in r.execute_command("FT._LIST")


@pytest.mark.usefixtures("search_index")
def test_initialize_adds_existing_models_to_models_set(
    r, registry, uid, tmp_path
):
    # A model Hash created before the models Set existed.
    record = {"model_id": f"{uid}-old", "name": "Old", "description": "d",
              "created_at_ms": 0, "status": "archived"}
    r.hset(f"model:{uid}-old", mapping=record)
    path = tmp_path / "models.json"
    path.write_text(json.dumps({"models": [record], "versions": []}))

    assert f"{uid}-old" not in [m.model_id for m in registry.list_models()]
    result = initialize(r, str(path))

    assert result["models_created"] == 0
    assert result["models_reindexed"] == 1
    assert r.sismember("models", f"{uid}-old")
    # The existing Hash is left exactly as it was.
    assert r.hgetall(f"model:{uid}-old") == {k: str(v)
                                             for k, v in record.items()}
    assert f"{uid}-old" in [m.model_id for m in registry.list_models()]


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

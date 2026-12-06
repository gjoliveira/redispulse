"""Model and version management (RedisRegistry)."""

import time

import pytest

from app import redis_registry
from app.schemas import ModelCreate, ModelVersionCreate


def test_create_and_get_model(r, registry, model):
    assert r.hgetall(f"model:{model.model_id}")["name"] == "Test model"
    assert registry.get_model(model.model_id) == model
    assert registry.get_model("no-such-model") is None


def test_duplicate_model_id_is_rejected(
    registry, model, monkeypatch
):
    monkeypatch.setattr(
        redis_registry,
        "now_ms",
        lambda: model.created_at_ms + 1000,
    )

    impostor = ModelCreate(
        model_id=model.model_id,
        name="Impostor",
        description=model.description,
    )

    assert registry.create_model(impostor) is False

    stored = registry.get_model(model.model_id)

    assert stored.name == "Test model"
    assert stored.created_at_ms == model.created_at_ms


def test_update_and_archive_model(registry, model):
    updated = registry.update_model(
        model.model_id, name="Renamed"
    )
    archived = registry.archive_model(model.model_id)

    assert updated.name == "Renamed"
    assert archived.status == "archived"

    # Registration timestamp must remain unchanged.
    assert updated.created_at_ms == model.created_at_ms
    assert archived.created_at_ms == model.created_at_ms

    assert registry.get_model(model.model_id) == archived
    assert registry.update_model("no-such-model", name="x") is None


def test_delete_unused_model(r, registry, model):
    assert registry.delete_model(model.model_id) is True
    assert not r.exists(f"model:{model.model_id}")
    assert not r.sismember("models", model.model_id)


def test_list_models_and_get_version(r, registry, model, version):
    assert r.sismember("models", model.model_id)
    assert model in registry.list_models()
    assert registry.get_version(version.version_id) == version
    assert registry.get_version("no-such-version") is None


def test_delete_model_in_use_is_rejected(
    r, registry, uid, model, version
):
    with pytest.raises(ValueError, match="versions"):
        registry.delete_model(model.model_id)

    # A model without versions but with inference history is also kept.
    other = ModelCreate(
        model_id=f"{uid}-used",
        name="u",
        description="",
    )

    assert registry.create_model(other)

    r.set(f"model-used:{other.model_id}", 1)

    with pytest.raises(ValueError, match="inference history"):
        registry.delete_model(other.model_id)

def test_create_and_list_versions(
    r, registry, model, add_version, monkeypatch
):
    base_time = model.created_at_ms

    # Register the first version.
    monkeypatch.setattr(
        redis_registry,
        "now_ms",
        lambda: base_time + 1000,
    )
    a = add_version(model.model_id, "v1")

    # Register the second version.
    monkeypatch.setattr(
        redis_registry,
        "now_ms",
        lambda: base_time + 2000,
    )
    b = add_version(model.model_id, "v2")

    versions = registry.list_versions(model.model_id)

    assert [v.version_id for v in versions] == [
        b.version_id,
        a.version_id,
    ]

    assert a.created_at_ms == base_time + 1000
    assert b.created_at_ms == base_time + 2000

    assert r.smembers(f"versions:{model.model_id}") == {
        a.version_id,
        b.version_id,
    }

def test_create_version_rejects_duplicates_and_missing_parent(
    r, registry, uid, model, version, monkeypatch
):
    monkeypatch.setattr(
        redis_registry,
        "now_ms",
        lambda: version.created_at_ms + 1000,
    )
    duplicate = ModelVersionCreate(
        version_id=version.version_id,
        model_id=model.model_id,
        version_label="other",
    )

    assert registry.create_version(duplicate) is False

    stored = registry.get_version(version.version_id)

    assert stored.version_label == version.version_label
    assert stored.created_at_ms == version.created_at_ms

    orphan = ModelVersionCreate(
        version_id=f"{uid}-orphan",
        model_id=f"{uid}-none",
        version_label="v1",
    )

    with pytest.raises(ValueError, match="Parent model"):
        registry.create_version(orphan)

    assert not r.exists(f"version:{uid}-orphan")


def test_update_and_archive_version(registry, model, version):
    updated = registry.update_version(
        version.version_id, "v9"
    )
    archived = registry.archive_version(version.version_id)

    assert updated.version_label == "v9"
    assert archived.status == "archived"

    # Registration timestamp must remain unchanged.
    assert updated.created_at_ms == version.created_at_ms
    assert archived.created_at_ms == version.created_at_ms

    assert registry.list_versions(model.model_id) == [archived]
    assert registry.archive_version("no-such-version") is None


def test_delete_version(r, registry, store, model, version, add_version, make_event):
    # Unused version: deleted and removed from its model's set.
    unused = add_version(model.model_id, "unused")
    assert registry.delete_version(unused.version_id) is True
    assert unused.version_id not in r.smembers(f"versions:{model.model_id}")

    # Version with inference history: kept.
    store.ingest_event(make_event())
    with pytest.raises(ValueError, match="inference history"):
        registry.delete_version(version.version_id)
    assert r.exists(f"version:{version.version_id}")


def test_model_timestamp_is_generated_automatically(
    registry, uid
):
    model = ModelCreate(
        model_id=f"{uid}-model",
        name="Test model",
        description="Timestamp validation",
    )
    before = time.time_ns() // 1_000_000
    assert registry.create_model(model)
    after = time.time_ns() // 1_000_000
    stored = registry.get_model(model.model_id)
    assert before <= stored.created_at_ms <= after

def test_version_timestamp_is_generated_automatically(
    registry, uid, model
):
    version = ModelVersionCreate(
        version_id=f"{uid}-v1",
        model_id=model.model_id,
        version_label="v1.0",
    )

    before = time.time_ns() // 1_000_000
    assert registry.create_version(version)
    after = time.time_ns() // 1_000_000
    stored = registry.get_version(version.version_id)
    assert before <= stored.created_at_ms <= after
    assert stored.created_at_ms >= model.created_at_ms

def test_version_cannot_be_created_before_model(
    r, registry, uid, model, monkeypatch
):
    monkeypatch.setattr(
        redis_registry,
        "now_ms",
        lambda: model.created_at_ms - 1000,
    )

    version = ModelVersionCreate(
        version_id=f"{uid}-invalid",
        model_id=model.model_id,
        version_label="v1.0",
    )
    with pytest.raises(
        ValueError,
        match="Version cannot be created before its model",
    ):
        registry.create_version(version)
    assert not r.exists(f"version:{version.version_id}")
    assert not r.sismember(
        f"versions:{model.model_id}",
        version.version_id,
    )

def test_version_can_have_same_timestamp_as_model(
    registry, uid, model, monkeypatch
):
    monkeypatch.setattr(
        redis_registry,
        "now_ms",
        lambda: model.created_at_ms,
    )

    version = ModelVersionCreate(
        version_id=f"{uid}-v1",
        model_id=model.model_id,
        version_label="v1.0",
    )

    assert registry.create_version(version)
    stored = registry.get_version(version.version_id)
    assert stored.created_at_ms == model.created_at_ms
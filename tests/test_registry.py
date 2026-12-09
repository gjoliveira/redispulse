"""Model and version management (RedisRegistry)."""

import pytest

from app.schemas import ModelCreate, ModelVersionCreate


def test_create_and_get_model_and_version(r, registry, model, version):
    # Each record is a Hash; the Sets index them.
    assert r.hgetall(f"model:{model.model_id}")["name"] == "Test model"
    assert r.sismember("models", model.model_id)
    assert r.sismember(f"versions:{model.model_id}", version.version_id)

    assert registry.get_model(model.model_id) == model
    assert registry.get_version(version.version_id) == version
    assert registry.list_versions(model.model_id) == [version]
    assert version.created_at_ms >= model.created_at_ms

    assert registry.get_model("no-such-model") is None
    assert registry.get_version("no-such-version") is None


def test_duplicate_ids_and_missing_parent_are_rejected(
    r, registry, uid, model, version
):
    impostor = ModelCreate(
        model_id=model.model_id, name="Impostor", description=""
    )
    assert registry.create_model(impostor) is False
    assert registry.get_model(model.model_id) == model  # unchanged

    duplicate = ModelVersionCreate(
        version_id=version.version_id,
        model_id=model.model_id,
        version_label="other",
        context_window=8192,
    )
    assert registry.create_version(duplicate) is False
    assert registry.get_version(version.version_id) == version  # unchanged

    orphan = ModelVersionCreate(
        version_id=f"{uid}-orphan",
        model_id=f"{uid}-none",
        version_label="v1",
        context_window=4096,
    )
    with pytest.raises(ValueError, match="Parent model"):
        registry.create_version(orphan)
    assert not r.exists(f"version:{orphan.version_id}")


def test_archiving_a_model_archives_its_versions(
    registry, uid, model, version, add_version
):
    second = add_version(model.model_id, "v2")

    archived = registry.archive_model(model.model_id)

    assert archived.status == "archived"
    assert archived.created_at_ms == model.created_at_ms
    for v in (version, second):
        assert registry.get_version(v.version_id).status == "archived"

    # An archived model accepts no new deployments.
    late = ModelVersionCreate(
        version_id=f"{uid}-v3",
        model_id=model.model_id,
        version_label="v3",
        context_window=4096,
    )
    with pytest.raises(ValueError, match="archived"):
        registry.create_version(late)

    assert registry.archive_model("no-such-model") is None


def test_records_in_use_cannot_be_deleted(
    r, registry, store, model, version, add_version, make_event
):
    # A model with versions is kept.
    with pytest.raises(ValueError, match="versions"):
        registry.delete_model(model.model_id)

    # An unused version is deleted and removed from its model's Set.
    unused = add_version(model.model_id, "unused")
    assert registry.delete_version(unused.version_id) is True
    assert not r.sismember(f"versions:{model.model_id}", unused.version_id)

    # A version with inference history is kept.
    store.ingest_event(make_event())
    with pytest.raises(ValueError, match="inference history"):
        registry.delete_version(version.version_id)
    assert r.exists(f"version:{version.version_id}")

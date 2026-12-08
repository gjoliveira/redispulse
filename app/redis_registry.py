"""
Manages the registry of the models / versions in Redis.
The registry is responsible for creating, updating, and deleting models and versions, as well as listing them.

Data structures used in Redis:

- ``models``: A set containing all model IDs.
- ``model:<model_id>``: A hash containing the details of a model.
- ``version:<version_id>``: A hash containing the details of a version.
- ``versions:<model_id>``: A set containing all version IDs for a given model.

"""
import redis
from app.schemas import (
    ModelCreate,
    Model,
    ModelVersionCreate,
    ModelVersion,
)

from app.utils.time import now_ms, truncate_ms

# Set of all model IDs, maintained with the model Hashes (like
# versions:<model_id> for versions), so models can be listed without
# scanning the keyspace.
MODELS_KEY = "models"


class RedisRegistry:
    def __init__(self, client: redis.Redis):
        self.client = client

    def list_models(self) -> list[Model]:
        """
        List all models in the registry (set), sorted by model_id.
        Each model is a hash with fields corresponding to the Model schema.

        - Hash key: model:<model_id>
        - Fields: model_id, name, description, status, created_at_ms

        - Set key: models
        - Members: model_id
        """
        model_ids = self.client.smembers(MODELS_KEY)

        with self.client.pipeline() as pipe:
            for model_id in model_ids:
                pipe.hgetall(f"model:{model_id}")
            records = pipe.execute()

        models = [Model.model_validate(data) for data in records if data]
        return sorted(models, key=lambda m: m.model_id)

    def get_version(self, version_id: str) -> ModelVersion | None:
        """
        Retrieve a model version by its ID. Returns None if the version does not exist.
            - Hash key: version:<version_id> -> hgetall returns a dict with fields corresponding to the ModelVersion schema
        """
        data = self.client.hgetall(f"version:{version_id}")

        if not data:
            return None

        return ModelVersion.model_validate(data)

    def get_model(self, model_id: str) -> Model | None:
        """
        Retrieve a model by its ID. Returns None if the model does not exist.
            - Hash key: model:<model_id> -> hgetall returns a dict with fields corresponding to the Model schema
        """
        key = f"model:{model_id}"

        data = self.client.hgetall(key)

        if not data:
            return None

        return Model.model_validate(data)
    
    def create_model(self, model: ModelCreate) -> bool:
        """
        Create a new model in the registry. Returns True if the model was created, False if a model with the same ID already exists.
        Timestamps are generated at the time of creation and stored in the model Hash as `created_at_ms` (only at registration time, not in the ModelCreate schema).
        """
        key = f"model:{model.model_id}"

        with self.client.pipeline() as pipe:
            while True:
                try:
                    pipe.watch(key)

                    # Reject duplicate model IDs.
                    if pipe.exists(key):
                        pipe.unwatch()
                        return False

                    # Generate the registration timestamp.
                    record = Model(
                        **model.model_dump(exclude={"created_at_ms"}),
                        created_at_ms=truncate_ms(now_ms()),
                    )

                    pipe.multi()

                    # Create all model fields together.
                    pipe.hset(
                        key,
                        mapping=record.model_dump(),
                    )

                    pipe.sadd(MODELS_KEY, model.model_id)

                    pipe.execute()
                    # Another client modified the key.
                    # Retry the operation.
                    return True

                except redis.WatchError:
                    continue

    def create_version(self, version: ModelVersionCreate) -> bool:
        """
        Create a new model version in the registry. Returns True if the version was created, False if a version with the same ID already exists.
        Timestamps are generated at the time of creation and stored in the version Hash as `created_at_ms` (only at registration time, not in the ModelVersionCreate schema).
        
        """
        model_key = f"model:{version.model_id}"
        version_key = f"version:{version.version_id}"
        versions_key = f"versions:{version.model_id}"

        with self.client.pipeline() as pipe:
            while True:
                try:
                    pipe.watch(
                        model_key,
                        version_key,
                        versions_key,
                    )

                    # Retrieve the parent model.
                    model_data = pipe.hgetall(model_key)

                    if not model_data:
                        pipe.unwatch()
                        raise ValueError(
                            "Parent model does not exist"
                        )

                    # Prevent duplicate version IDs.
                    if pipe.exists(version_key):
                        pipe.unwatch()
                        return False

                    parent = Model.model_validate(model_data)
                    # Prevent new deployments for archived models.
                    if parent.status == "archived":
                        pipe.unwatch()
                        raise ValueError(
                            "Cannot create a version for an archived model"
                        )

                    created_at_ms = truncate_ms(now_ms())

                    # Ensure temporal consistency.
                    if created_at_ms < parent.created_at_ms:
                        pipe.unwatch()
                        raise ValueError(
                            "Version cannot be created before its model"
                        )

                    record = ModelVersion(
                        **version.model_dump(
                            exclude={"created_at_ms"}
                        ),
                        created_at_ms=created_at_ms,
                    )

                    pipe.multi()

                    pipe.hset(
                        version_key,
                        mapping=record.model_dump(),
                    )

                    pipe.sadd(
                        versions_key,
                        version.version_id,
                    )

                    pipe.execute()
                    return True

                except redis.WatchError:
                    continue

    def list_versions(self, model_id: str) -> list[ModelVersion]:
        """
        List all versions of a model, ordered by registration timestamp (descending) and version ID (ascending).

        Returns an empty list if the model exists but has no versions.
        Raises ValueError if the model does not exist.

        Each version is a hash with fields corresponding to the ModelVersion schema.

        - Hash key: version:<version_id>
        - Fields: version_id, model_id, version_label, context_window,
        status, created_at_ms
        - Set key: versions:<model_id>
        - Members: version_id
        """
        if self.get_model(model_id) is None:
            raise ValueError("Model does not exist")

        version_ids = self.client.smembers(
            f"versions:{model_id}"
        )

        versions = []

        for version_id in version_ids:
            data = self.client.hgetall(f"version:{version_id}")

            if data:
                versions.append(ModelVersion.model_validate(data))

        return sorted(
                versions,
                key=lambda v: (-v.created_at_ms, v.version_id)
            )

    def _update_hash(self, key: str, updates: dict, schema):
        """Atomically apply ``updates`` to an existing Hash.

        WATCH + MULTI/EXEC guarantees the HSET only commits if the Hash
        still exists unchanged since it was read, so a concurrent delete
        can never be undone by recreating a partial record. The returned
        object is built from the watched snapshot plus our updates, i.e.
        exactly the state this transaction committed (re-reading after
        EXEC could observe a later delete or update instead).
        """
        with self.client.pipeline() as pipe:
            while True:
                try:
                    pipe.watch(key)

                    data = pipe.hgetall(key)

                    if not data:
                        pipe.unwatch()
                        return None

                    if updates:
                        pipe.multi()
                        pipe.hset(key, mapping=updates)
                        pipe.execute()
                    else:
                        pipe.unwatch()

                    return schema.model_validate({**data, **updates})

                except redis.WatchError:
                    # The Hash changed (or was deleted); re-check and retry.
                    continue

    def update_model(
        self,
        model_id: str,
        name: str | None = None,
        description: str | None = None,
    ) -> Model | None:
        """
        Update the name and/or description of a model. Returns the updated model, or None if the model does not exist.
        """
        updates = {}

        if name is not None:
            updates["name"] = name

        if description is not None:
            updates["description"] = description

        return self._update_hash(f"model:{model_id}", updates, Model)

    def archive_model(self, model_id: str) -> Model | None:
        """
        Archive a model and all its associated versions atomically.
        Returns the updated model, or None if the model does not exist.
        """
        model_key = f"model:{model_id}"
        versions_key = f"versions:{model_id}"

        with self.client.pipeline() as pipe:
            while True:
                try:
                    pipe.watch(model_key, versions_key)

                    model_data = pipe.hgetall(model_key)

                    if not model_data:
                        pipe.unwatch()
                        return None

                    version_ids = pipe.smembers(versions_key)

                    version_keys = [
                        f"version:{version_id}"
                        for version_id in version_ids
                    ]

                    if version_keys:
                        pipe.watch(*version_keys)

                    for version_key in version_keys:
                        if not pipe.exists(version_key):
                            # Validate the watched snapshot before reporting
                            # a database inconsistency.
                            pipe.multi()
                            pipe.execute()

                            raise ValueError("Associated version does not exist")

                    updated_model = Model.model_validate(
                        {**model_data, "status": "archived"}
                    )

                    pipe.multi()

                    pipe.hset(model_key, "status", "archived")

                    for version_key in version_keys:
                        pipe.hset(version_key, "status", "archived")

                    pipe.execute()

                    return updated_model

                except redis.WatchError:
                    continue

    def update_version(
        self,
        version_id: str,
        version_label: str,
    ) -> ModelVersion | None:
        """
        Update the version label of a model version. Returns the updated version, or None if the version does not exist.
        """
        return self._update_hash(
            f"version:{version_id}",
            {"version_label": version_label},
            ModelVersion,
        )

    def archive_version(
        self,
        version_id: str,
    ) -> ModelVersion | None:
        """
        Archive a model version. Returns the updated version, or None if the version does not exist.
        """
        return self._update_hash(
            f"version:{version_id}", {"status": "archived"}, ModelVersion
        )

    def delete_version(self, version_id: str) -> bool:
        """
        Delete a model version. Returns True if the version was deleted, or False if the version does not exist.
        """
        version_key = f"version:{version_id}"
        used_key = f"version-used:{version_id}"
        stream_key = f"events:{version_id}"

        with self.client.pipeline() as pipe:
            while True:
                try:
                    pipe.watch(version_key, used_key, stream_key)

                    data = pipe.hgetall(version_key)

                    if not data:
                        pipe.unwatch()
                        return False

                    # Never delete a version with event history.
                    if pipe.exists(used_key) or pipe.exists(stream_key):
                        pipe.unwatch()
                        raise ValueError(
                            "Cannot delete a version with inference history"
                        )

                    versions_key = f"versions:{data['model_id']}"

                    pipe.multi()
                    pipe.delete(version_key)
                    pipe.srem(versions_key, version_id)
                    pipe.execute()

                    return True

                except redis.WatchError:
                    continue
    
    def delete_model(self, model_id: str) -> bool:
        """
        Delete a model. Returns True if the model was deleted, or False if the model does not exist.
        """
        model_key = f"model:{model_id}"
        versions_key = f"versions:{model_id}"
        used_key = f"model-used:{model_id}"

        with self.client.pipeline() as pipe:
            while True:
                try:
                    pipe.watch(model_key, versions_key, used_key)

                    if not pipe.exists(model_key):
                        pipe.unwatch()
                        return False

                    # Cannot delete models with versions.
                    if pipe.scard(versions_key) > 0:
                        pipe.unwatch()
                        raise ValueError(
                            "Cannot delete a model with versions"
                        )

                    # Preserve models that have inference history.
                    if pipe.exists(used_key):
                        pipe.unwatch()
                        raise ValueError(
                            "Cannot delete a model with inference history"
                        )

                    pipe.multi()
                    pipe.delete(model_key)
                    pipe.delete(versions_key)
                    pipe.srem(MODELS_KEY, model_id)
                    pipe.execute()

                    return True

                except redis.WatchError:
                    continue






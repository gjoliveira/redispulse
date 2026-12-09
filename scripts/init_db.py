"""Initialize RedisPulse: register models/versions, create the search index and load the Redis Functions.
(Database seeding script for development and testing - populates Redis with a known set of models and versions (config/models.json))

Idempotent: existing models and versions are left untouched, and the
index is only created if it does not exist. Never deletes data.

    python -m scripts.init_db
"""

import json
import os

import redis

from app.redis_events import RedisEventStore
from app.redis_registry import MODELS_KEY, RedisRegistry
from app.schemas import ModelCreate, ModelVersionCreate

CONFIG_PATH = "config/models.json"


def initialize(client: redis.Redis, config_path: str = CONFIG_PATH) -> dict:
    with open(config_path) as file:
        config = json.load(file)

    registry = RedisRegistry(client)

    # create_* return False when the ID already exists.
    models = [registry.create_model(ModelCreate(**m)) for m in config["models"]]
    versions = [
        registry.create_version(ModelVersionCreate(**v)) for v in config["versions"]
    ]

    # Configured models that already existed may predate the models Set;
    # add them to it (SADD only, the model Hashes are not touched).
    existing = [
        m["model_id"]
        for m, created in zip(config["models"], models)
        if not created
    ]
    reindexed = client.sadd(MODELS_KEY, *existing) if existing else 0

    store = RedisEventStore(client)
    store.ensure_search_index()
    store.ensure_functions()

    return {
        "models_created": sum(models),
        "models_existing": len(models) - sum(models),
        "models_reindexed": reindexed,
        "versions_created": sum(versions),
        "versions_existing": len(versions) - sum(versions),
    }


def main():
    client = redis.Redis.from_url(
        os.getenv("REDIS_URL", "redis://localhost:6379"),
        decode_responses=True,
    )
    result = initialize(client)

    print(
        f"Models:   {result['models_created']} created, "
        f"{result['models_existing']} already present "
        f"({result['models_reindexed']} added to the models Set)"
    )
    print(
        f"Versions: {result['versions_created']} created, "
        f"{result['versions_existing']} already present"
    )
    print("Search index idx:events ready")
    print("Redis Functions (metrics) loaded")


if __name__ == "__main__":
    main()

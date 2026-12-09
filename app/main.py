
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import redis
from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.redis_events import RedisEventStore
from app.redis_registry import RedisRegistry
from app.schemas import (
    InferenceEvent,
    Model,
    ModelCreate,
    ModelUpdate,
    ModelVersion,
    ModelVersionCreate,
    VersionUpdate,
)

redis_client = redis.Redis.from_url(
    os.getenv("REDIS_URL", "redis://localhost:6379"),
    decode_responses=True,
)

registry = RedisRegistry(redis_client)
store = RedisEventStore(redis_client)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Filtering and search need the index; creating it is idempotent.
    try:
        store.ensure_search_index()
    except redis.RedisError as exc:
        logging.warning("Could not ensure the search index: %s", exc)

    # Metrics are computed by Redis Functions; loading them is idempotent.
    try:
        store.ensure_functions()
    except redis.RedisError as exc:
        logging.warning("Could not load the Redis Functions: %s", exc)
    yield


app = FastAPI(title="RedisPulse", lifespan=lifespan)


def not_found(what: str):
    return HTTPException(status_code=404, detail=f"{what} not found")


def require_version(version_id: str) -> ModelVersion:
    version = registry.get_version(version_id)
    if version is None:
        raise not_found("Version")
    return version


@app.get("/")
def home():
    # Send visitors to the monitoring dashboard.
    return RedirectResponse(url="/dashboard/")


@app.get("/health")
def health():
    try:
        redis_client.ping()
        return {"api": "ok", "redis": "connected"}
    except redis.RedisError:
        raise HTTPException(
            status_code=503,
            detail="Redis is unavailable",
        )


# --- models (Q1, Q3) -----------------------------------------------------

@app.get("/models")
def list_models() -> list[Model]:
    return registry.list_models()


@app.post("/models", status_code=201)
def create_model(model: ModelCreate) -> Model:
    if not registry.create_model(model):
        raise HTTPException(409, "Model already exists")
    return registry.get_model(model.model_id) # return the model registered in Redis (including created_at_ms)


@app.get("/models/{model_id}")
def get_model(model_id: str) -> Model:
    model = registry.get_model(model_id)
    if model is None:
        raise not_found("Model")
    return model


@app.patch("/models/{model_id}")
def update_model(model_id: str, update: ModelUpdate) -> Model:
    model = registry.update_model(model_id, update.name, update.description)
    if model is None:
        raise not_found("Model")
    return model


@app.post("/models/{model_id}/archive")
def archive_model(model_id: str) -> Model:
    model = registry.archive_model(model_id)
    if model is None:
        raise not_found("Model")
    return model


@app.delete("/models/{model_id}", status_code=204)
def delete_model(model_id: str):
    try:
        deleted = registry.delete_model(model_id)
    except ValueError as exc:  # has versions or inference history
        raise HTTPException(409, str(exc))
    if not deleted:
        raise not_found("Model")
    return Response(status_code=204)


# --- versions (Q2, Q3) ---------------------------------------------------

@app.get("/models/{model_id}/versions")
def list_versions(model_id: str) -> list[ModelVersion]:
    try:
        return registry.list_versions(model_id)
    except ValueError:
        raise not_found("Model")


@app.post("/versions", status_code=201)
def create_version(version: ModelVersionCreate) -> ModelVersion:
    try:
        created = registry.create_version(version)

    except ValueError as exc:
        if str(exc) == "Parent model does not exist":
            raise not_found("Model") from exc

        raise HTTPException(409, str(exc)) from exc

    if not created:
        raise HTTPException(409, "Version already exists")

    return require_version(version.version_id)


@app.get("/versions/{version_id}")
def get_version(version_id: str) -> ModelVersion:
    return require_version(version_id)


@app.patch("/versions/{version_id}")
def update_version(version_id: str, update: VersionUpdate) -> ModelVersion:
    version = registry.update_version(version_id, update.version_label)
    if version is None:
        raise not_found("Version")
    return version


@app.post("/versions/{version_id}/archive")
def archive_version(version_id: str) -> ModelVersion:
    version = registry.archive_version(version_id)
    if version is None:
        raise not_found("Version")
    return version


@app.delete("/versions/{version_id}", status_code=204)
def delete_version(version_id: str):
    try:
        deleted = registry.delete_version(version_id)
    except ValueError as exc:  # has inference history
        raise HTTPException(409, str(exc))
    if not deleted:
        raise not_found("Version")
    return Response(status_code=204)


# --- events (Q4-Q8) ------------------------------------------------------

@app.post("/events", status_code=201)
def ingest_event(event: InferenceEvent):
    try:
        accepted = store.ingest_event(event)
    except ValueError as exc:  # unknown/archived version, bad timestamp
        raise HTTPException(422, str(exc))
    if not accepted:
        raise HTTPException(409, "Request ID already ingested")
    return {"request_id": event.request_id}


@app.get("/events")
def filter_events(
    version_id: str,
    start_ms: int,
    end_ms: int,
    status: Literal["success", "error"] | None = None,
    min_latency_ms: float | None = None,
    limit: int = 100,
    fields: str | None = None,
) -> list[InferenceEvent] | list[dict]:
    try:
        selected_fields = (
            [field.strip() for field in fields.split(",")]
            if fields is not None
            else None
        )

        return store.filter_events(
            version_id,
            start_ms,
            end_ms,
            status,
            min_latency_ms,
            limit,
            fields=selected_fields,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.get("/events/{request_id}")
def get_event(request_id: str) -> InferenceEvent:
    event = store.get_event(request_id)
    if event is None:
        raise not_found("Event")
    return event


@app.get("/versions/{version_id}/events")
def latest_events(version_id: str, limit: int = 10) -> list[InferenceEvent]:
    require_version(version_id)
    try:
        return store.get_latest_events(version_id, limit)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.get("/errors")
def search_errors(
    keyword: str,
    version_id: str | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    limit: int = 100,
) -> list[InferenceEvent]:
    try:
        return store.search_errors(keyword, version_id, limit, start_ms, end_ms)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


# --- metrics (Q9, Q10) ---------------------------------------------------

@app.get("/versions/{version_id}/metrics")
def get_metrics(version_id: str, window: int = 5):
    require_version(version_id)
    try:
        return store.get_metrics(version_id, window)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.get("/compare")
def compare_versions(version_a: str, version_b: str, window: int = 5):
    require_version(version_a)
    require_version(version_b)
    try:
        return store.compare_versions(version_a, version_b, window)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


# --- dashboard -----------------------------------------------------------

# Serve the static monitoring dashboard. It is same-origin with the API, so
# the page can call the endpoints above without any CORS configuration.
app.mount(
    "/dashboard",
    StaticFiles(directory=Path(__file__).parent / "static", html=True),
    name="dashboard",
)

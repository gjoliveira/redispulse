"""HTTP API (app/main.py) against the isolated test Redis.

The app's module-level Redis objects are replaced by ones bound to the test
Redis. The TestClient is not used as a context manager, so the startup hook
never runs against the development Redis.
"""

import time

import pytest
from fastapi.testclient import TestClient

from app import main, redis_registry
from app.redis_events import RedisEventStore
from app.redis_registry import RedisRegistry


@pytest.fixture
def client(r, monkeypatch):
    monkeypatch.setattr(main, "redis_client", r)
    monkeypatch.setattr(main, "registry", RedisRegistry(r))
    monkeypatch.setattr(main, "store", RedisEventStore(r))
    return TestClient(main.app)


def test_health(client):
    assert client.get("/health").json() == {"api": "ok", "redis": "connected"}


def test_dashboard_is_served(client):
    page = client.get("/dashboard/")
    assert page.status_code == 200
    assert "RedisPulse" in page.text
    # "/" redirects to the dashboard.
    assert client.get("/", follow_redirects=False).status_code == 307


def test_model_and_version_management(client, uid):
    model = {
        "model_id": f"{uid}-m",
        "name": "M",
        "description": "d",
    }

    version = {
        "version_id": f"{uid}-v1",
        "model_id": f"{uid}-m",
        "version_label": "v1",
        "status": "active",
    }

    m = f"/models/{uid}-m"
    v = f"/versions/{uid}-v1"

    # --- Model registration ---

    response = client.post("/models", json=model)

    assert response.status_code == 201

    stored_model = response.json()

    assert stored_model["model_id"] == model["model_id"]
    assert stored_model["created_at_ms"] > 0

    # Duplicate registration must not modify the model.
    assert client.post("/models", json=model).status_code == 409
    assert client.get(m).json() == stored_model

    # Invalid request.
    assert client.post(
        "/models", json={"model_id": "x"}
    ).status_code == 422

    # List models.
    assert f"{uid}-m" in [
        x["model_id"] for x in client.get("/models").json()
    ]

    # Update model.
    updated_model = client.patch(
        m, json={"name": "Renamed"}
    ).json()

    assert updated_model["name"] == "Renamed"
    assert (
        updated_model["created_at_ms"]
        == stored_model["created_at_ms"]
    )

    # --- Version registration ---

    response = client.post("/versions", json=version)

    assert response.status_code == 201

    stored_version = response.json()

    assert stored_version["version_id"] == version["version_id"]
    assert (
        stored_version["created_at_ms"]
        >= stored_model["created_at_ms"]
    )

    # Duplicate registration must not modify the version.
    assert client.post("/versions", json=version).status_code == 409
    assert client.get(v).json() == stored_version

    # Version without a parent model.
    orphan = {
        **version,
        "version_id": f"{uid}-v2",
        "model_id": f"{uid}-none",
    }

    assert client.post("/versions", json=orphan).status_code == 404

    # List versions.
    assert client.get(f"{m}/versions").json() == [stored_version]

    # Update version.
    updated_version = client.patch(
        v, json={"version_label": "v9"}
    ).json()

    assert updated_version["version_label"] == "v9"
    assert (
        updated_version["created_at_ms"]
        == stored_version["created_at_ms"]
    )

    # Archive version.
    archived_version = client.post(f"{v}/archive").json()

    assert archived_version["status"] == "archived"
    assert (
        archived_version["created_at_ms"]
        == stored_version["created_at_ms"]
    )

    # A version without events has valid zero metrics.
    idle = client.get(f"{v}/metrics")

    assert idle.status_code == 200
    assert idle.json()["request_count"] == 0
    assert idle.json()["average_latency_ms"] is None

    # A model with versions cannot be deleted.
    assert client.delete(m).status_code == 409
    assert client.delete(v).status_code == 204
    assert client.get(v).status_code == 404
    assert client.delete(m).status_code == 204
    assert client.get(m).status_code == 404

    assert f"{uid}-m" not in [
        x["model_id"] for x in client.get("/models").json()
    ]


@pytest.mark.usefixtures("search_index")
def test_event_workflow(client, uid, model, version, make_event, now):
    ok, failed = make_event(), make_event("error", latency_ms=900)
    vid = version.version_id

    for event in (ok, failed):
        response = client.post("/events", json=event.model_dump())
        assert response.status_code == 201
        assert response.json() == {"request_id": event.request_id}

    assert client.post("/events", json=ok.model_dump()).status_code == 409
    ghost = make_event(version_id=f"{uid}-ghost")
    assert client.post("/events", json=ghost.model_dump()).status_code == 422

    assert client.get(f"/events/{ok.request_id}").json() == ok.model_dump()
    assert client.get("/events/no-such-request").status_code == 404

    latest = client.get(f"/versions/{vid}/events", params={"limit": 1}).json()
    assert [e["request_id"] for e in latest] == [failed.request_id]

    filtered = client.get("/events", params={
        "version_id": vid, "start_ms": now - 60_000, "end_ms": now,
        "status": "error", "min_latency_ms": 500,
    }).json()
    assert [e["request_id"] for e in filtered] == [failed.request_id]
    assert client.get("/events", params={
        "version_id": vid, "start_ms": now, "end_ms": now - 1,
    }).status_code == 422

    found = client.get("/errors", params={"keyword": "timeout",
                                          "version_id": vid}).json()
    assert [e["request_id"] for e in found] == [failed.request_id]
    assert client.get("/errors", params={"keyword": "two words"}).status_code == 422

    metrics = client.get(f"/versions/{vid}/metrics", params={"window": 5}).json()
    assert metrics["request_count"] == 2
    assert metrics["error_rate"] == 0.5
    assert client.get(f"/versions/{vid}/metrics",
                      params={"window": 7}).status_code == 422
    assert client.get(f"/versions/{uid}-ghost/metrics").status_code == 404

    compared = client.get("/compare", params={"version_a": vid,
                                              "version_b": vid}).json()
    assert compared["version_a"]["metrics"]["request_count"] == 2
    assert client.get("/compare", params={"version_a": vid,
                                          "version_b": f"{uid}-ghost"}).status_code == 404


def test_api_generates_registration_timestamps(client, uid):
    model = {
        "model_id": f"{uid}-m",
        "name": "Test model",
        "description": "Timestamp validation",
    }

    before = time.time_ns() // 1_000_000
    response = client.post("/models", json=model)
    after = time.time_ns() // 1_000_000
    assert response.status_code == 201

    stored_model = response.json()
    assert before <= stored_model["created_at_ms"] <= after
    version = {
        "version_id": f"{uid}-v1",
        "model_id": model["model_id"],
        "version_label": "v1.0",
    }
    before = time.time_ns() // 1_000_000
    response = client.post("/versions", json=version)
    after = time.time_ns() // 1_000_000
    assert response.status_code == 201

    stored_version = response.json()
    assert before <= stored_version["created_at_ms"] <= after
    assert (
        stored_version["created_at_ms"]
        >= stored_model["created_at_ms"]
    )


def test_api_rejects_invalid_temporal_ordering(
    client, model, uid, monkeypatch
):
    monkeypatch.setattr(
        redis_registry,
        "now_ms",
        lambda: model.created_at_ms - 1000,
    )
    version = {
        "version_id": f"{uid}-invalid",
        "model_id": model.model_id,
        "version_label": "v1.0",
    }
    response = client.post("/versions", json=version)
    assert response.status_code == 409
    assert client.get(
        f"/versions/{version['version_id']}"
    ).status_code == 404
    assert client.get(
        f"/models/{model.model_id}/versions"
    ).json() == []
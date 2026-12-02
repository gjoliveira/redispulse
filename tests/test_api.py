"""HTTP API (app/main.py) against the isolated test Redis.

The app's module-level Redis objects are replaced by ones bound to the test
Redis. The TestClient is not used as a context manager, so the startup hook
never runs against the development Redis.
"""

import pytest
from fastapi.testclient import TestClient

from app import main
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
    model = {"model_id": f"{uid}-m", "name": "M", "description": "d",
             "created_at_ms": 0}
    version = {"version_id": f"{uid}-v1", "model_id": f"{uid}-m",
               "version_label": "v1", "created_at_ms": 0, "status": "active"}
    m, v = f"/models/{uid}-m", f"/versions/{uid}-v1"

    assert client.post("/models", json=model).status_code == 201
    assert client.post("/models", json=model).status_code == 409
    assert client.post("/models", json={"model_id": "x"}).status_code == 422
    assert f"{uid}-m" in [x["model_id"] for x in client.get("/models").json()]
    assert client.patch(m, json={"name": "Renamed"}).json()["name"] == "Renamed"

    assert client.post("/versions", json=version).status_code == 201
    assert client.post("/versions", json=version).status_code == 409
    orphan = {**version, "version_id": f"{uid}-v2", "model_id": f"{uid}-none"}
    assert client.post("/versions", json=orphan).status_code == 404
    assert client.get(f"{m}/versions").json() == [version]
    assert client.patch(v, json={"version_label": "v9"}).json()["version_label"] == "v9"
    assert client.post(f"{v}/archive").json()["status"] == "archived"
    # A version without events has valid zero metrics, not a 404.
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
    assert f"{uid}-m" not in [x["model_id"] for x in client.get("/models").json()]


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

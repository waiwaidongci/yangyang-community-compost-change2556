"""HTTP-level tests for the pairing API (auth dependency overridden)."""
import uuid

import pytest
from fastapi.testclient import TestClient

from src.app import app
from src.security import current_user
from src.domain.pairing_demo import (
    CANONICAL_FRONT,
    CANONICAL_REAR,
    LATE_FRONT,
    LATE_REAR,
)


@pytest.fixture()
def client():
    app.dependency_overrides[current_user] = lambda: {
        "id": uuid.uuid4(), "username": "pairing-test", "role": "reader", "active": True,
    }
    yield TestClient(app)
    app.dependency_overrides.clear()


def _payload(front, rear, rule=None):
    return {
        "front": [{"slot": s, "direction": d, "source": src} for s, d, src in front],
        "rear": [{"slot": s, "direction": d, "source": src} for s, d, src in rear],
        "rule": rule or {"min_lag": 6, "max_lag": 24, "ideal_lag": 12},
    }


def test_demo_readback_endpoint(client):
    response = client.get("/api/pairing/demo")
    assert response.status_code == 200
    summary = response.json()["summary"]
    assert summary["batch_count"] == 6
    assert summary["worst_deviation_slots"] == 4
    assert summary["worst_batch_nos"] == ["B01"]


def test_recommend_endpoint_and_validation(client):
    response = client.post(
        "/api/pairing/recommend",
        json=_payload(CANONICAL_FRONT, CANONICAL_REAR),
    )
    assert response.status_code == 200
    data = response.json()
    assert [p["batch_no"] for p in data["pairs"]] == ["B01", "B02", "B03", "B04", "B05", "B06"]
    assert data["pairs"][0]["front_slot"] == 20
    assert data["pairs"][0]["rear_slot"] == 28

    bad = client.post("/api/pairing/recommend", json={"front": [], "rear": []})
    assert bad.status_code == 422

    bad_rule = client.post(
        "/api/pairing/recommend",
        json=_payload(CANONICAL_FRONT, CANONICAL_REAR,
                      {"min_lag": 6, "max_lag": 24, "ideal_lag": 30}),
    )
    assert bad_rule.status_code == 422


def test_board_label_repare_readback_lifecycle(client):
    created = client.post("/api/pairing/boards", json={"min_lag": 6, "max_lag": 24, "ideal_lag": 12})
    assert created.status_code == 201
    board_id = created.json()["board_id"]

    labeled = client.post(
        f"/api/pairing/boards/{board_id}/label-plan",
        json=_payload(CANONICAL_FRONT, CANONICAL_REAR),
    )
    assert labeled.status_code == 200
    assert labeled.json()["board"]["batch_count"] == 6

    # 同一前槽再贴别的批号 -> 409
    conflict = client.post(
        f"/api/pairing/boards/{board_id}/commit",
        json={"batch_no": "B99", "front_slot": 20, "rear_slot": 99, "direction": 1},
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "label_order_conflict"

    # 晚到记录重配：原 6 批锁定保留，新增 B07
    repaired = client.post(
        f"/api/pairing/boards/{board_id}/repare",
        json=_payload(CANONICAL_FRONT + LATE_FRONT, CANONICAL_REAR + LATE_REAR),
    )
    assert repaired.status_code == 200
    plan = repaired.json()["plan"]
    assert plan["summary"]["batch_count"] == 7
    locked = [p for p in plan["pairs"] if p["label_locked"]]
    assert {(p["batch_no"], p["front_slot"], p["rear_slot"]) for p in locked} == {
        ("B01", 20, 28), ("B02", 38, 50), ("B03", 57, 69),
        ("B04", 74, 86), ("B05", 96, 108), ("B06", 118, 130),
    }
    new = [p for p in plan["pairs"] if not p["label_locked"]]
    assert [(p["batch_no"], p["front_slot"], p["rear_slot"]) for p in new] == [("B07", 150, 162)]

    # 补签新批
    committed = client.post(
        f"/api/pairing/boards/{board_id}/commit",
        json={"batch_no": "B07", "front_slot": 150, "rear_slot": 162,
              "direction": "up", "labeler": "晚到接料员"},
    )
    assert committed.status_code == 200
    assert committed.json()["board"]["batch_count"] == 7

    readback = client.get(f"/api/pairing/boards/{board_id}/readback")
    assert readback.status_code == 200
    assert "B07" in readback.json()["markdown"]
    assert readback.json()["board"]["batch_count"] == 7


def test_missing_board_404(client):
    response = client.get(f"/api/pairing/boards/{uuid.uuid4()}")
    assert response.status_code == 404


def test_pairing_routes_require_authentication():
    # 不覆盖依赖时，没有 Authorization 头应被拦截（当前用户依赖走 HTTPBearer）
    client = TestClient(app)
    response = client.get("/api/pairing/demo")
    assert response.status_code == 401

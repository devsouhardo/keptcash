from fastapi.testclient import TestClient

from app.main import app


def test_healthz_shape():
    r = TestClient(app).get("/healthz")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["db"] in ("up", "down")

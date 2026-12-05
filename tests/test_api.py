"""The HTTP layer itself: auth, error shape, validation, docs."""

from fastapi.testclient import TestClient

from bookly.api import create_app
from bookly.backend.local import LocalBackend


def client(key=None, send=None):
    headers = {"X-Bookly-Key": send} if send is not None else {}
    return TestClient(create_app(LocalBackend.from_seed(), api_key=key), headers=headers)


def test_service_key_required_when_configured():
    assert client(key="s3cret").get("/orders/BK-1002").status_code == 401
    assert client(key="s3cret", send="wrong").get("/orders/BK-1002").json()["error"]["code"] == "UNAUTHORIZED"
    assert client(key="s3cret", send="s3cret").get("/orders/BK-1002").status_code == 200


def test_errors_have_one_shape():
    r = client().get("/orders/BK-9999")
    assert r.status_code == 404
    assert r.json() == {"error": {"code": "ORDER_NOT_FOUND", "message": "No order BK-9999."}}


def test_bad_input_is_a_422_in_the_same_shape():
    r = client().post("/returns", json={"order_id": "BK-1002"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "INVALID_REQUEST"
    assert client().get("/orders").status_code == 422  # customer_id is required


def test_docs_list_every_system():
    spec = client().get("/openapi.json").json()
    tags = {tag for path in spec["paths"].values() for op in path.values() for tag in op.get("tags", [])}
    assert tags == {"accounts", "orders", "shipping", "returns", "support"}
    assert len([op for path in spec["paths"].values() for op in path]) == 15

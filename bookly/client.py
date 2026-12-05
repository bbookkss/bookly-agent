"""How the agent's tools talk to the Bookly API: plain HTTP, with every call recorded for the trace.

Two ways to reach the API, same code path:
- BOOKLY_API_URL set: real HTTP to a running API (how the hosted demo runs).
- Not set: the API runs in-process (tests, the CLI). Requests still go through FastAPI's routing,
  validation and error handling; they just don't cross a network.
"""

from __future__ import annotations

import time
from urllib.parse import quote

import httpx

from bookly import config
from bookly.errors import ApiError


class BooklyClient:
    def __init__(self, http: httpx.Client, backend=None):
        self.http = http
        self.backend = backend  # only set in-process; tests use it to change data behind the API's back
        self.calls: list[dict] = []

    @classmethod
    def in_process(cls, backend=None) -> "BooklyClient":
        from fastapi.testclient import TestClient

        from bookly.api import create_app
        from bookly.backend import make_backend

        backend = backend or make_backend()
        key = config.api_key()
        http = TestClient(create_app(backend, api_key=key), headers={"X-Bookly-Key": key or ""})
        return cls(http, backend)

    @classmethod
    def from_env(cls) -> "BooklyClient":
        url = config.api_url()
        if url:
            http = httpx.Client(base_url=url, headers={"X-Bookly-Key": config.api_key() or ""}, timeout=15)
            return cls(http)
        return cls.in_process()

    # --- transport ------------------------------------------------------

    def _request(self, method: str, path: str, **kw) -> dict:
        start = time.perf_counter()
        try:
            r = self.http.request(method, path, **kw)
        except httpx.HTTPError as e:
            self.calls.append({"method": method, "path": path, "status": None, "ms": _ms(start)})
            raise ApiError(503, "BACKEND_UNAVAILABLE", f"Bookly API unreachable: {type(e).__name__}") from e
        self.calls.append({"method": method, "path": path, "status": r.status_code, "ms": _ms(start)})
        body = r.json() if r.content else {}
        if r.status_code >= 400:
            err = body.get("error", {}) if isinstance(body, dict) else {}
            raise ApiError(r.status_code, err.get("code", "HTTP_ERROR"), err.get("message", r.text[:200]))
        return body

    def _get_or_none(self, path: str, **kw) -> dict | None:
        try:
            return self._request("GET", path, **kw)
        except ApiError as e:
            if e.status == 404:
                return None
            raise

    # --- accounts -------------------------------------------------------

    def lookup_customer(self, email: str) -> dict | None:
        return self._get_or_none("/accounts/customers/lookup", params={"email": email})

    def get_customer(self, customer_id: str) -> dict | None:
        return self._get_or_none(f"/accounts/customers/{quote(customer_id)}")

    def create_password_reset(self, customer_id: str) -> dict:
        return self._request("POST", f"/accounts/customers/{quote(customer_id)}/password-resets")

    # --- orders ---------------------------------------------------------

    def list_orders(self, customer_id: str) -> list[dict]:
        return self._request("GET", "/orders", params={"customer_id": customer_id})["orders"]

    def get_order(self, order_id: str) -> dict | None:
        return self._get_or_none(f"/orders/{quote(order_id)}")

    def cancel_order(self, order_id: str, reason: str) -> dict:
        return self._request("POST", f"/orders/{quote(order_id)}/cancel", json={"reason": reason})

    def apply_promotion(self, order_id: str, code: str, amount_cents: int) -> dict:
        return self._request("POST", f"/orders/{quote(order_id)}/promotions",
                             json={"code": code, "amount_cents": amount_cents})

    # --- shipping -------------------------------------------------------

    def get_shipment(self, order_id: str) -> dict | None:
        return self._get_or_none(f"/shipping/orders/{quote(order_id)}/shipment")

    def confirm_postal(self, order_id: str, postal_code: str) -> dict:
        return self._request(
            "POST", f"/shipping/orders/{quote(order_id)}/confirm-postal", json={"postal_code": postal_code}
        )

    # --- returns --------------------------------------------------------

    def list_returns(self, order_id: str) -> list[dict]:
        return self._request("GET", "/returns", params={"order_id": order_id})["returns"]

    def get_return(self, return_id: str) -> dict | None:
        return self._get_or_none(f"/returns/{quote(return_id)}")

    def create_return(self, order_id: str, skus: list[str], reason: str) -> dict:
        return self._request("POST", "/returns", json={"order_id": order_id, "skus": skus, "reason": reason})

    # --- support --------------------------------------------------------

    def list_tickets(self, customer_id: str) -> list[dict]:
        return self._request("GET", "/support/tickets", params={"customer_id": customer_id})["tickets"]

    def create_ticket(self, **body) -> dict:
        return self._request("POST", "/support/tickets", json=body)

    def log_conversation(self, **body) -> dict:
        return self._request("POST", "/support/conversations", json=body)


def _ms(start: float) -> int:
    return round((time.perf_counter() - start) * 1000)

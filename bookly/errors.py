"""One error type shared by the backends, the API and the API client."""

from __future__ import annotations


class ApiError(Exception):
    """An expected failure with a stable code, e.g. ORDER_NOT_FOUND (404) or NOT_CANCELLABLE (409)."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message

    def to_dict(self) -> dict:
        return {"error": {"code": self.code, "message": self.message}}


def not_found(code: str, message: str) -> ApiError:
    return ApiError(404, code, message)


def conflict(code: str, message: str) -> ApiError:
    return ApiError(409, code, message)

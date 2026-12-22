from typing import Any

import orjson
from fastapi import Request, Response


def json_response(content: object, status_code: int = 200, headers: dict[str, str] | None = None) -> Response:
    return Response(orjson.dumps(content), status_code=status_code, headers=headers, media_type="application/json")


class GatewayError(Exception):
    def __init__(self, status_code: int, error_type: str, message: str, headers: dict[str, str] | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_type = error_type
        self.message = message
        self.headers = headers or {}

    def to_openai_body(self) -> dict[str, Any]:
        return {"error": {"type": self.error_type, "message": self.message, "code": self.error_type}}


def invalid_request(message: str) -> GatewayError:
    return GatewayError(400, "invalid_request_error", message)


async def gateway_error_to_response(_: Request, error: Exception) -> Response:
    assert isinstance(error, GatewayError)  # noqa: S101 - FastAPI calls this handler only for GatewayError
    return json_response(error.to_openai_body(), status_code=error.status_code, headers=error.headers)

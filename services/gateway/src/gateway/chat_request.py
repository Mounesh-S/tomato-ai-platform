from typing import Any

import orjson
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from gateway.errors import invalid_request

MAX_CHOICES = 10


class ChatCompletionRequest(BaseModel):
    # Fields the gateway never reads (top_p, stop, ...) pass through to the provider untouched.
    model_config = ConfigDict(extra="allow")

    model: str = Field(min_length=1)
    # May be empty when the X-Tomato-Prompt header supplies the messages.
    messages: list[dict[str, Any]] = Field(default_factory=list)
    prompt_variables: dict[str, Any] | None = None
    stream: bool = False
    stream_options: dict[str, Any] | None = None
    max_tokens: int | None = Field(default=None, gt=0)
    max_completion_tokens: int | None = Field(default=None, gt=0)
    n: int | None = Field(default=None, ge=1, le=MAX_CHOICES)
    temperature: float | None = Field(default=None, ge=0, le=2)
    tools: list[dict[str, Any]] | None = None
    functions: list[dict[str, Any]] | None = None
    response_format: dict[str, Any] | None = None
    user: str | None = None


def parse_chat_request(raw_body: bytes) -> ChatCompletionRequest:
    # orjson reads numbers too big for 64 bits as floats; kept as ints they would break every later orjson.dumps.
    try:
        body = orjson.loads(raw_body)
    except orjson.JSONDecodeError as error:
        raise invalid_request(f"body: not valid JSON ({error})") from error
    try:
        return ChatCompletionRequest.model_validate(body)
    except ValidationError as error:
        first_error = error.errors()[0]
        field_path = ".".join(str(part) for part in first_error["loc"]) or "body"
        raise invalid_request(f"{field_path}: {first_error['msg']}") from error

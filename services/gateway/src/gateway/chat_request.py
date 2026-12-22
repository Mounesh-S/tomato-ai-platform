from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from gateway.errors import invalid_request


class ChatCompletionRequest(BaseModel):
    # Fields we don't read (temperature, tools, ...) pass through to the provider untouched.
    model_config = ConfigDict(extra="allow")

    model: str = Field(min_length=1)
    # May be empty when the X-Tomato-Prompt header supplies the messages.
    messages: list[dict[str, Any]] = Field(default_factory=list)
    prompt_variables: dict[str, Any] | None = None
    stream: bool = False
    stream_options: dict[str, Any] | None = None
    max_tokens: int | None = Field(default=None, gt=0)
    max_completion_tokens: int | None = Field(default=None, gt=0)


def parse_chat_request(raw_body: bytes) -> ChatCompletionRequest:
    try:
        return ChatCompletionRequest.model_validate_json(raw_body)
    except ValidationError as error:
        first_error = error.errors()[0]
        field_path = ".".join(str(part) for part in first_error["loc"]) or "body"
        raise invalid_request(f"{field_path}: {first_error['msg']}") from error

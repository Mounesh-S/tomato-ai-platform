from collections.abc import Iterator
from typing import Any, Protocol

import jsonschema
import orjson
import regex
from referencing import Registry
from referencing.exceptions import Unresolvable

from gateway.errors import invalid_request
from gateway.providers.base import ChatBody

MAX_REPORTED_ERRORS = 5
MAX_EXPECTED_CHARACTERS = 120
PATTERN_TIMEOUT_S = 0.05
REFERENCE_KEYS = ("$ref", "$dynamicRef")


class AnswerCheck(Protocol):
    def find_errors(self, answer_text: str) -> list[str]: ...


class JsonObjectCheck:
    def find_errors(self, answer_text: str) -> list[str]:
        try:
            answer = orjson.loads(answer_text)
        except orjson.JSONDecodeError as error:
            return [f"not valid JSON: {error}"]
        return [] if isinstance(answer, dict) else ["the answer must be a JSON object"]


class JsonSchemaCheck:
    def __init__(self, schema: dict[str, Any]) -> None:
        reject_unsafe_keywords(schema)
        try:
            jsonschema.Draft202012Validator.check_schema(schema)
        except jsonschema.SchemaError as error:
            message = f"response_format.json_schema.schema is not a valid JSON schema: {error.message}"
            raise invalid_request(message) from error
        self._slow_patterns: set[str] = set()
        # An empty registry fetches nothing: no outside $ref can reach a URL or file.
        validator_class = jsonschema.validators.extend(  # type: ignore[no-untyped-call]
            jsonschema.Draft202012Validator, {"pattern": self._check_pattern}
        )
        self._validator = validator_class(schema, registry=Registry())

    def find_errors(self, answer_text: str) -> list[str]:
        try:
            answer = orjson.loads(answer_text)
        except orjson.JSONDecodeError as error:
            return [f"not valid JSON: {error}"]
        try:
            errors = sorted(self._validator.iter_errors(answer), key=lambda error: list(error.absolute_path))
        except Unresolvable as error:
            raise invalid_request("response_format.json_schema.schema has a $ref that points nowhere") from error
        return [broken_rule(error) for error in errors[:MAX_REPORTED_ERRORS]]

    def _check_pattern(
        self, validator: jsonschema.protocols.Validator, pattern: str, instance: object, schema: object
    ) -> Iterator[jsonschema.ValidationError]:
        if not isinstance(instance, str):
            return
        # Python's re can take minutes on a crafted pattern and stalls every request; regex can stop early.
        if pattern not in self._slow_patterns:
            try:
                if regex.search(pattern, instance, timeout=PATTERN_TIMEOUT_S) is None:
                    yield jsonschema.ValidationError("does not match the pattern")
                return
            except TimeoutError:
                self._slow_patterns.add(pattern)
        yield jsonschema.ValidationError("the pattern is too slow to check")


def reject_unsafe_keywords(schema: object) -> None:
    # Outside references would make the gateway fetch any URL or local file the client names.
    if isinstance(schema, list):
        for item in schema:
            reject_unsafe_keywords(item)
    if not isinstance(schema, dict):
        return
    for key in REFERENCE_KEYS:
        reference = schema.get(key)
        if isinstance(reference, str) and not reference.startswith("#"):
            raise invalid_request(f"response_format.json_schema.schema: only local {key} values ('#...') are allowed")
    if "patternProperties" in schema:
        raise invalid_request("response_format.json_schema.schema: patternProperties is not supported")
    for value in schema.values():
        reject_unsafe_keywords(value)


def broken_rule(error: jsonschema.ValidationError) -> str:
    # Built from the schema only: jsonschema's own message quotes the answer's value, which may be PII.
    expected = repr(error.validator_value)
    if len(expected) > MAX_EXPECTED_CHARACTERS:
        expected = expected[:MAX_EXPECTED_CHARACTERS] + "…"
    return f"{error.json_path}: breaks the '{error.validator}' rule (schema expects {expected})"


def answer_check_for(response_format: object) -> AnswerCheck | None:
    if not isinstance(response_format, dict) or response_format.get("type") in (None, "text"):
        return None
    if response_format["type"] == "json_object":
        return JsonObjectCheck()
    if response_format["type"] == "json_schema":
        json_schema = response_format.get("json_schema")
        if not isinstance(json_schema, dict) or not isinstance(json_schema.get("schema"), dict):
            raise invalid_request("response_format.json_schema.schema must be a JSON schema object")
        return JsonSchemaCheck(json_schema["schema"])
    raise invalid_request(f"response_format.type '{response_format['type']}' is not supported")


def answer_errors(answer_check: AnswerCheck, completion: ChatBody) -> tuple[str | None, list[str]]:
    # Returns the first failing answer and its errors; answers that only call tools are not checked.
    for choice in completion.get("choices") or []:
        content = (choice.get("message") or {}).get("content")
        if isinstance(content, str):
            errors = answer_check.find_errors(content)
            if errors:
                return content, errors
    return None, []

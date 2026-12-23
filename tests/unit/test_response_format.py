import time
from pathlib import Path

import orjson
import pytest

from gateway.errors import GatewayError
from gateway.guardrails.response_format import JsonSchemaCheck

CONTACT_SCHEMA = {
    "type": "object",
    "properties": {
        "phone": {"type": "integer"},
        "email": {"type": "string", "pattern": "^[a-z]+@example\\.com$"},
        "plan": {"enum": ["basic", "pro"]},
    },
    "required": ["phone", "email", "plan"],
}


def test_schema_errors_name_the_rule_without_repeating_the_answer() -> None:
    answer = {"phone": "9876543210", "email": "asha.k@gmail.com", "plan": "Asha Kumar"}

    errors = JsonSchemaCheck(CONTACT_SCHEMA).find_errors(orjson.dumps(answer).decode())

    assert errors == [
        "$.email: breaks the 'pattern' rule (schema expects '^[a-z]+@example\\\\.com$')",
        "$.phone: breaks the 'type' rule (schema expects 'integer')",
        "$.plan: breaks the 'enum' rule (schema expects ['basic', 'pro'])",
    ]
    assert not any(value in error for error in errors for value in answer.values())


def test_missing_fields_and_bad_json_are_still_reported() -> None:
    check = JsonSchemaCheck(CONTACT_SCHEMA)

    assert check.find_errors('{"phone": 1, "email": "a@example.com"}') == [
        "$: breaks the 'required' rule (schema expects ['phone', 'email', 'plan'])"
    ]
    assert check.find_errors("{not json")[0].startswith("not valid JSON: ")


@pytest.mark.parametrize("reference", ["file:///etc/hostname.json", "http://127.0.0.1:9/secret", "other.json#/x"])
def test_references_outside_the_schema_are_refused_before_any_fetch(reference: str) -> None:
    schema = {"type": "object", "properties": {"plan": {"$ref": reference}}}

    with pytest.raises(GatewayError) as refused:
        JsonSchemaCheck(schema)

    assert refused.value.status_code == 400


def test_an_outside_reference_hidden_behind_an_id_is_never_fetched(tmp_path: Path) -> None:
    secret_file = tmp_path / "secret.json"
    secret_file.write_text('{"const": "SECRET"}')
    schema = {"$id": secret_file.as_uri(), "$ref": "#/$defs/plan", "$defs": {"plan": {"$ref": "#/missing"}}}

    with pytest.raises(GatewayError) as refused:
        JsonSchemaCheck(schema).find_errors('"x"')

    assert refused.value.status_code == 400
    assert "SECRET" not in refused.value.message


def test_local_references_still_work() -> None:
    schema = {"$defs": {"plan": {"enum": ["basic", "pro"]}}, "properties": {"plan": {"$ref": "#/$defs/plan"}}}

    errors = JsonSchemaCheck(schema).find_errors('{"plan": "gold"}')

    assert errors == ["$.plan: breaks the 'enum' rule (schema expects ['basic', 'pro'])"]


def test_a_pattern_that_backtracks_forever_is_cut_short() -> None:
    schema = {"type": "array", "items": {"type": "string", "pattern": "^(a|aa)+$"}}
    answer = orjson.dumps(["a" * 40 + "!"] * 20).decode()

    started_at = time.perf_counter()
    errors = JsonSchemaCheck(schema).find_errors(answer)

    assert time.perf_counter() - started_at < 0.5
    assert errors
    assert all("'pattern' rule" in error for error in errors)


def test_pattern_properties_are_refused() -> None:
    with pytest.raises(GatewayError):
        JsonSchemaCheck({"type": "object", "patternProperties": {"^x": {"type": "string"}}})

import orjson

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

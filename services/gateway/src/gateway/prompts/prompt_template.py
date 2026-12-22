import re
from typing import Any

import orjson

from gateway.errors import invalid_request

VARIABLE_PATTERN = re.compile(r"\{\{\s*([A-Za-z_]\w*)\s*\}\}")


def variable_text(value: object) -> str:
    return value if isinstance(value, str) else orjson.dumps(value).decode()


def render_messages(
    prompt_name: str, template_messages: tuple[dict[str, Any], ...], variables: dict[str, Any]
) -> list[dict[str, Any]]:
    needed = {name for message in template_messages for name in VARIABLE_PATTERN.findall(message["content"])}
    missing = sorted(needed - variables.keys())
    if missing:
        raise invalid_request(f"Prompt '{prompt_name}' needs prompt_variables: {', '.join(missing)}")
    return [
        {
            **message,
            "content": VARIABLE_PATTERN.sub(lambda match: variable_text(variables[match[1]]), message["content"]),
        }
        for message in template_messages
    ]

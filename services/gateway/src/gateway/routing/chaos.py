FAIL_PROVIDER_DIRECTIVE = "fail-provider"


def parse_chaos_header(header_value: str | None) -> frozenset[str]:
    # "fail-provider=groq" or "fail-provider=groq,gemini": these providers fail for this one request.
    if not header_value:
        return frozenset()
    failing_providers: set[str] = set()
    for directive in header_value.split(";"):
        directive_name, _, provider_names = directive.partition("=")
        if directive_name.strip().lower() == FAIL_PROVIDER_DIRECTIVE:
            failing_providers.update(name.strip().lower() for name in provider_names.split(",") if name.strip())
    return frozenset(failing_providers)

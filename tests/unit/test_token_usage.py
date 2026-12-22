from gateway.limits.token_usage import usage_from_provider, usage_or_estimate


def test_hidden_thinking_tokens_count_as_completion() -> None:
    usage = usage_from_provider({"prompt_tokens": 40, "completion_tokens": 2, "total_tokens": 64})
    assert usage is not None
    assert usage.completion_tokens == 24
    assert usage.total_tokens == 64


def test_missing_usage_is_estimated_and_marked() -> None:
    usage = usage_or_estimate(None, {"messages": [{"role": "user", "content": "x" * 400}]}, answer_characters=80)
    assert usage.estimated
    assert usage.completion_tokens == 20
    assert usage.prompt_tokens > 100

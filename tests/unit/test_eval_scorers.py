from eval_runner.scorers import ExactScorer, JsonFieldsScorer


async def test_exact_ignores_case_spacing_and_final_full_stop() -> None:
    assert (await ExactScorer().score("  Refund  Approved.", "refund approved", {})).value == 1.0
    assert (await ExactScorer().score("refund denied", "refund approved", {})).value == 0.0


async def test_json_fields_scores_the_share_of_expected_fields() -> None:
    expected = {"decision": "refund", "amount": 499}
    assert (await JsonFieldsScorer().score('{"decision": "Refund", "amount": 499, "x": 1}', expected, {})).value == 1.0
    assert (
        await JsonFieldsScorer().score('```json\n{"decision": "refund", "amount": 5}\n```', expected, {})
    ).value == 0.5
    assert (await JsonFieldsScorer().score("not json", expected, {})).value == 0.0

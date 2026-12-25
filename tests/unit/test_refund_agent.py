from typing import Any

import fakeredis
import orjson
from pydantic import BaseModel

from refund_agent.agent_tools import AgentToolbox, ToolResult
from refund_agent.refund_agent import (
    CLAIM_CHECKS,
    UNBACKED_CLAIM_REPLY,
    AgentReply,
    AgentStep,
    AssistantTurn,
    ChatHistory,
    Decision,
    RefundAgent,
    ToolCall,
    ToolStarted,
    recent_turns,
)


class OrderIdArguments(BaseModel):
    order_id: str


class FakeIssueRefund:
    name = "issue_refund"
    description = "refund"
    arguments_model = OrderIdArguments

    def __init__(self) -> None:
        self.refunded: list[str] = []

    async def run(self, arguments: OrderIdArguments) -> ToolResult:
        self.refunded.append(arguments.order_id)
        return {"refunded": True}


class ScriptedModel:
    # Returns the queued turns in order and records what it was sent.
    def __init__(self, turns: list[AssistantTurn]) -> None:
        self.turns = turns
        self.seen: list[list[dict[str, Any]]] = []
        self.models: list[str] = []

    async def next_turn(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], session_id: str, model: str
    ) -> AssistantTurn:
        self.seen.append(list(messages))
        self.models.append(model)
        return (
            self.turns.pop(0)
            if self.turns
            else AssistantTurn(None, [ToolCall("c9", "issue_refund", '{"order_id": "1"}')])
        )


def final(reply: str, decision: str) -> AssistantTurn:
    return AssistantTurn(orjson.dumps({"reply": reply, "decision": decision}).decode(), [])


def make_agent(model: ScriptedModel, tool: FakeIssueRefund, max_steps: int = 6) -> RefundAgent:
    history = ChatHistory(fakeredis.FakeAsyncRedis(), ttl_s=60)
    return RefundAgent(model, AgentToolbox([tool]), history, max_steps)


async def test_tool_call_then_answer() -> None:
    tool = FakeIssueRefund()
    model = ScriptedModel(
        [AssistantTurn(None, [ToolCall("c1", "issue_refund", '{"order_id": "1042"}')]), final("Done!", "refunded")]
    )
    agent_reply = await make_agent(model, tool).reply("s1", "refund 1042")
    assert tool.refunded == ["1042"]
    assert agent_reply.decision is Decision.REFUNDED
    assert agent_reply.reply == "Done!"
    assert model.seen[1][-1] == {"role": "tool", "tool_call_id": "c1", "content": '{"refunded":true}'}


async def test_claimed_refund_without_the_tool_is_sent_back_once() -> None:
    tool = FakeIssueRefund()
    model = ScriptedModel(
        [
            final("Refunded!", "refunded"),
            AssistantTurn(None, [ToolCall("c1", "issue_refund", '{"order_id": "1042"}')]),
            final("Your refund is done.", "refunded"),
        ]
    )
    agent_reply = await make_agent(model, tool).reply("s1", "refund 1042")
    assert model.seen[1][-1] == {"role": "user", "content": CLAIM_CHECKS[Decision.REFUNDED]}
    assert tool.refunded == ["1042"]
    assert agent_reply.decision is Decision.REFUNDED
    assert agent_reply.reply == "Your refund is done."


async def test_a_repeated_false_claim_never_reaches_the_customer() -> None:
    tool = FakeIssueRefund()
    model = ScriptedModel([final("Refunded!", "refunded"), final("Refunded, really!", "refunded")])
    agent_reply = await make_agent(model, tool).reply("s1", "refund 1042")
    assert tool.refunded == []
    assert agent_reply.decision is Decision.UNRESOLVED
    assert agent_reply.reply == UNBACKED_CLAIM_REPLY


async def test_bad_tool_name_and_arguments_go_back_as_errors() -> None:
    model = ScriptedModel(
        [
            AssistantTurn(None, [ToolCall("c1", "delete_database", "{}"), ToolCall("c2", "issue_refund", "{oops")]),
            final("Sorry", "needs_more_info"),
        ]
    )
    agent_reply = await make_agent(model, FakeIssueRefund()).reply("s1", "hi")
    assert [step.result["error"].split(":")[0] for step in agent_reply.steps] == [
        "unknown tool delete_database",
        "bad arguments",
    ]


async def test_agent_stops_after_max_steps() -> None:
    agent_reply = await make_agent(ScriptedModel([]), FakeIssueRefund(), max_steps=3).reply("s1", "loop forever")
    assert agent_reply.decision is Decision.UNRESOLVED
    assert len(agent_reply.steps) == 3


async def test_conversation_continues_across_messages() -> None:
    model = ScriptedModel([final("Which order?", "needs_more_info"), final("Thanks", "answered")])
    agent = make_agent(model, FakeIssueRefund())
    await agent.reply("s1", "I want a refund")
    await agent.reply("s1", "Order 1042")
    assert [message["role"] for message in model.seen[1]] == ["user", "assistant", "user"]


def test_history_is_cut_only_where_a_customer_message_starts() -> None:
    messages = [{"role": "user"}, {"role": "assistant"}, {"role": "tool"}] * 20
    kept = recent_turns(messages)
    assert kept[0]["role"] == "user"
    assert len(kept) <= 40


async def test_run_reports_each_tool_as_it_starts_and_finishes() -> None:
    model = ScriptedModel(
        [AssistantTurn(None, [ToolCall("c1", "issue_refund", '{"order_id": "1042"}')]), final("Done", "refunded")]
    )
    events = [event async for event in make_agent(model, FakeIssueRefund()).run("s1", "refund 1042")]
    assert [type(event) for event in events] == [ToolStarted, AgentStep, AgentReply]


async def test_the_model_that_starts_a_reply_finishes_it() -> None:
    first = AssistantTurn(None, [ToolCall("c1", "issue_refund", '{"order_id": "1042"}')], served_by="model-a")
    model = ScriptedModel([first, final("Done", "refunded")])
    await make_agent(model, FakeIssueRefund()).reply("s1", "refund 1042")
    assert model.models == ["auto", "model-a"]


async def test_the_reply_points_to_the_gateway_call_that_wrote_it() -> None:
    first = AssistantTurn(None, [ToolCall("c1", "issue_refund", '{"order_id": "1042"}')], gateway_request_id="req-1")
    last = AssistantTurn(
        orjson.dumps({"reply": "Done", "decision": "refunded"}).decode(), [], gateway_request_id="req-2"
    )
    agent_reply = await make_agent(ScriptedModel([first, last]), FakeIssueRefund()).reply("s1", "refund 1042")
    assert agent_reply.gateway_request_id == "req-2"

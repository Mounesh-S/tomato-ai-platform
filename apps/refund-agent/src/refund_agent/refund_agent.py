import datetime
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

import orjson
import redis.asyncio as aioredis
from openai import AsyncOpenAI

from refund_agent.agent_tools import AgentToolbox, ToolResult

logger = logging.getLogger("refund_agent")

MAX_HISTORY_MESSAGES = 40
AUTO_MODEL = "auto"


class Decision(StrEnum):
    REFUNDED = "refunded"
    ESCALATED = "escalated"
    DENIED = "denied"
    NEEDS_MORE_INFO = "needs_more_info"
    ANSWERED = "answered"
    UNRESOLVED = "unresolved"


# Checked by the gateway on every final answer (one repair try), on any provider.
FINAL_ANSWER_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "agent_reply",
        "schema": {
            "type": "object",
            "properties": {
                "reply": {"type": "string", "minLength": 1},
                "decision": {"type": "string", "enum": [decision.value for decision in Decision]},
            },
            "required": ["reply", "decision"],
        },
    },
}
# Money decisions are only believed when a tool actually did them.
ACTION_DECISIONS = {
    "issue_refund": ("refunded", Decision.REFUNDED),
    "escalate_to_human": ("escalated", Decision.ESCALATED),
}
CLAIM_CHECKS = {
    Decision.REFUNDED: "You told the customer the refund is done, but issue_refund was not called. "
    "If the rules allow it, call issue_refund now; if not, correct your reply.",
    Decision.ESCALATED: "You told the customer a person will follow up, but escalate_to_human was not called. "
    "Call it now, or correct your reply.",
}
UNBACKED_CLAIM_REPLY = "Sorry, I couldn't finish that just now. Nothing has changed on your order; please try again."


@dataclass(frozen=True, slots=True)
class ToolCall:
    call_id: str
    name: str
    arguments: str


@dataclass(frozen=True, slots=True)
class AssistantTurn:
    content: str | None
    tool_calls: list[ToolCall]
    # Tool calls exactly as the model sent them: Gemini needs its thought_signature back on the next turn.
    raw_tool_calls: list[dict[str, Any]] = field(default_factory=list)
    served_by: str = AUTO_MODEL
    gateway_request_id: str = ""


@dataclass(frozen=True, slots=True)
class ToolStarted:
    tool: str
    arguments: str


@dataclass(frozen=True, slots=True)
class AgentStep:
    tool: str
    arguments: str
    result: ToolResult


@dataclass(slots=True)
class AgentReply:
    reply: str
    decision: Decision
    steps: list[AgentStep] = field(default_factory=list)
    # The gateway call that wrote this reply, so its trace can be opened in the admin console.
    gateway_request_id: str = ""


# What a running reply reports, in order: each tool as it starts and finishes, then the reply.
AgentEvent = ToolStarted | AgentStep | AgentReply


class ChatModel(Protocol):
    async def next_turn(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], session_id: str, model: str
    ) -> AssistantTurn: ...


class GatewayChatModel:
    # The agent's only way to a model: our gateway, with its own key, prompt and session id.
    def __init__(self, openai_client: AsyncOpenAI, prompt_reference: str) -> None:
        self._openai_client = openai_client
        self._prompt_reference = prompt_reference

    async def next_turn(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], session_id: str, model: str
    ) -> AssistantTurn:
        # The SDK types messages as its own TypedDicts; plain dicts are what it sends anyway.
        raw_response = await self._openai_client.chat.completions.with_raw_response.create(  # type: ignore[call-overload]
            model=model,
            messages=messages,
            tools=tools,
            response_format=FINAL_ANSWER_FORMAT,
            extra_headers={"X-Tomato-Prompt": self._prompt_reference, "X-Tomato-Session": session_id},
            extra_body={"prompt_variables": {"today": datetime.date.today().isoformat()}},
        )
        completion = raw_response.parse()
        message = completion.choices[0].message
        tool_calls = [
            ToolCall(call.id, call.function.name, call.function.arguments)
            for call in message.tool_calls or []
            if call.type == "function"
        ]
        raw_tool_calls = [call.model_dump(exclude_none=True) for call in message.tool_calls or []]
        return AssistantTurn(
            content=message.content,
            tool_calls=tool_calls,
            raw_tool_calls=raw_tool_calls,
            served_by=completion.model,
            gateway_request_id=raw_response.headers.get("X-Tomato-Request-Id", ""),
        )


class ChatHistory:
    # Conversations live in Redis, so any agent process can continue any chat.
    def __init__(self, redis_client: aioredis.Redis, ttl_s: int) -> None:
        self._redis_client = redis_client
        self._ttl_s = ttl_s

    async def load(self, session_id: str) -> list[dict[str, Any]]:
        stored = await self._redis_client.get(self._key(session_id))
        return list(orjson.loads(stored)) if stored else []

    async def save(self, session_id: str, messages: list[dict[str, Any]]) -> None:
        await self._redis_client.set(self._key(session_id), orjson.dumps(recent_turns(messages)), ex=self._ttl_s)

    @staticmethod
    def _key(session_id: str) -> str:
        return f"agent:history:{session_id}"


def recent_turns(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Cut only where a customer message starts, so a tool result never loses the call it answers.
    if len(messages) <= MAX_HISTORY_MESSAGES:
        return messages
    turn_starts = [index for index, message in enumerate(messages) if message.get("role") == "user"]
    cut_at = next((index for index in turn_starts if len(messages) - index <= MAX_HISTORY_MESSAGES), turn_starts[-1])
    return messages[cut_at:]


class RefundAgent:
    def __init__(self, chat_model: ChatModel, toolbox: AgentToolbox, chat_history: ChatHistory, max_steps: int) -> None:
        self._chat_model = chat_model
        self._toolbox = toolbox
        self._chat_history = chat_history
        self._max_steps = max_steps

    async def reply(self, session_id: str, customer_message: str) -> AgentReply:
        async for event in self.run(session_id, customer_message):
            if isinstance(event, AgentReply):
                return event
        raise RuntimeError("agent run ended without a reply")

    async def run(self, session_id: str, customer_message: str) -> AsyncIterator[AgentEvent]:
        messages = [*await self._chat_history.load(session_id), {"role": "user", "content": customer_message}]
        steps: list[AgentStep] = []
        gateway_session = f"agent-{session_id}"
        # The model that starts a reply finishes it: a second model mid-way distrusts the first one's steps.
        model = AUTO_MODEL
        gateway_request_id = ""
        claim_checked = False
        for _ in range(self._max_steps):
            turn = await self._chat_model.next_turn(messages, self._toolbox.tool_definitions(), gateway_session, model)
            model = turn.served_by
            gateway_request_id = turn.gateway_request_id
            if not turn.tool_calls:
                messages.append({"role": "assistant", "content": turn.content or ""})
                reply_text, claimed = parse_answer(turn.content)
                if not claim_checked and claimed in CLAIM_CHECKS and not actions_done(steps):
                    # A model that says it acted without calling the tool gets one chance to really do it.
                    claim_checked = True
                    messages.append({"role": "user", "content": CLAIM_CHECKS[claimed]})
                    continue
                await self._chat_history.save(session_id, messages)
                yield final_reply(reply_text, claimed, steps, gateway_request_id)
                return
            messages.append(assistant_tool_message(turn))
            for tool_call in turn.tool_calls:
                yield ToolStarted(tool_call.name, tool_call.arguments)
                result = await self._toolbox.call(tool_call.name, tool_call.arguments)
                step = AgentStep(tool_call.name, tool_call.arguments, result)
                steps.append(step)
                yield step
                messages.append(
                    {"role": "tool", "tool_call_id": tool_call.call_id, "content": orjson.dumps(result).decode()}
                )
        # Out of steps: say so honestly rather than guess.
        await self._chat_history.save(session_id, messages)
        yield AgentReply(
            "Sorry, I couldn't finish checking this. Please share your order number and I'll try again.",
            Decision.UNRESOLVED,
            steps,
            gateway_request_id,
        )


def assistant_tool_message(turn: AssistantTurn) -> dict[str, Any]:
    tool_calls = turn.raw_tool_calls or [
        {"id": call.call_id, "type": "function", "function": {"name": call.name, "arguments": call.arguments}}
        for call in turn.tool_calls
    ]
    return {"role": "assistant", "content": turn.content, "tool_calls": tool_calls}


def parse_answer(content: str | None) -> tuple[str, Decision]:
    try:
        answer = orjson.loads(content or "")
        return str(answer["reply"]), Decision(answer["decision"])
    except (orjson.JSONDecodeError, KeyError, TypeError, ValueError):
        return content or "", Decision.ANSWERED


def actions_done(steps: list[AgentStep]) -> set[Decision]:
    return {
        decision
        for step in steps
        for tool, (result_flag, decision) in ACTION_DECISIONS.items()
        if step.tool == tool and step.result.get(result_flag) is True
    }


def final_reply(reply_text: str, claimed: Decision, steps: list[AgentStep], gateway_request_id: str) -> AgentReply:
    done = actions_done(steps)
    if done:
        decision = Decision.REFUNDED if Decision.REFUNDED in done else Decision.ESCALATED
        return AgentReply(reply_text, decision, steps, gateway_request_id)
    if claimed in CLAIM_CHECKS:
        # Still claiming an action no tool did: the customer must not read that it happened.
        logger.warning("model claimed %s without the tool doing it", claimed)
        return AgentReply(UNBACKED_CLAIM_REPLY, Decision.UNRESOLVED, steps, gateway_request_id)
    return AgentReply(reply_text, claimed, steps, gateway_request_id)

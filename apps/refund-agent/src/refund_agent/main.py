import dataclasses
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

import openai
import orjson
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from openai import AsyncOpenAI
from pydantic import BaseModel, Field

from refund_agent.agent_setup import PROMPT_NAME, AgentSetup
from refund_agent.agent_tools import shop_toolbox
from refund_agent.refund_agent import (
    AgentEvent,
    AgentReply,
    AgentStep,
    ChatHistory,
    GatewayChatModel,
    RefundAgent,
    ToolStarted,
)
from refund_agent.shop_store import ShopStore
from tomato_common.connections import Connections
from tomato_common.fixed_window_limiter import FixedWindowLimiter
from tomato_common.service import create_service
from tomato_common.settings import get_settings

CHAT_PAGE = (Path(__file__).parent / "static" / "chat.html").read_text()
# An eval-style retry would double the cost of a public demo, so the SDK does not retry.
GATEWAY_TIMEOUT_S = 90.0
EVENT_NAMES: dict[type, str] = {ToolStarted: "tool_started", AgentStep: "tool_finished", AgentReply: "reply"}


@dataclasses.dataclass(frozen=True, slots=True)
class AgentState:
    refund_agent: RefundAgent
    shop_store: ShopStore
    visitor_limiter: FixedWindowLimiter


@asynccontextmanager
async def set_up_refund_agent(app: FastAPI, connections: Connections) -> AsyncIterator[None]:
    settings = get_settings()
    agent_setup = AgentSetup(connections.postgres_pool, settings)
    api_key = await agent_setup.prepare()
    openai_client = AsyncOpenAI(
        api_key=api_key.plain_key,
        base_url=f"{settings.gateway_internal_url}/v1",
        timeout=GATEWAY_TIMEOUT_S,
        max_retries=0,
    )
    shop_store = ShopStore(connections.postgres_pool)
    app.state.agent = AgentState(
        refund_agent=RefundAgent(
            GatewayChatModel(openai_client, PROMPT_NAME),
            shop_toolbox(shop_store),
            ChatHistory(connections.redis_client, settings.refund_agent_history_ttl_s),
            settings.refund_agent_max_steps,
        ),
        shop_store=shop_store,
        visitor_limiter=FixedWindowLimiter(
            connections.redis_client, "agent-chat", settings.refund_agent_messages_per_hour, window_s=3600
        ),
    )
    try:
        yield
    finally:
        await openai_client.close()
        await agent_setup.revoke(api_key)


def get_agent_state(request: Request) -> AgentState:
    agent_state: AgentState = request.app.state.agent
    return agent_state


app = create_service("refund-agent", health_path="/agent/health", setup=set_up_refund_agent)


class ChatMessage(BaseModel):
    session_id: str = Field(pattern=r"^[A-Za-z0-9-]{8,64}$")
    message: str = Field(min_length=1, max_length=2_000)


@app.get("/agent", include_in_schema=False)
async def show_chat_page() -> HTMLResponse:
    return HTMLResponse(CHAT_PAGE)


async def check_visitor_limit(request: Request, agent_state: AgentState) -> None:
    # The page is public, so each visitor gets a fair share of the demo's budget.
    limit_check = await agent_state.visitor_limiter.check(request.client.host if request.client else "unknown")
    if not limit_check.allowed:
        raise HTTPException(
            429, "Too many messages from this address; try later", {"Retry-After": str(limit_check.retry_after_s)}
        )


def gateway_error_text(error: openai.APIError) -> str:
    if isinstance(error, openai.RateLimitError):
        return "The demo is busy or has used its budget; please try again later"
    return f"The AI service had a problem: {type(error).__name__}"


def event_line(event: AgentEvent) -> bytes:
    return orjson.dumps({"event": EVENT_NAMES[type(event)], **dataclasses.asdict(event)}) + b"\n"


@app.post("/agent/api/chat")
async def chat(
    request: Request, chat_message: ChatMessage, agent_state: Annotated[AgentState, Depends(get_agent_state)]
) -> dict[str, Any]:
    await check_visitor_limit(request, agent_state)
    try:
        agent_reply = await agent_state.refund_agent.reply(chat_message.session_id, chat_message.message)
    except openai.APIError as error:
        status = 429 if isinstance(error, openai.RateLimitError) else 502
        raise HTTPException(status, gateway_error_text(error)) from error
    return dataclasses.asdict(agent_reply)


@app.post("/agent/api/chat/stream")
async def chat_live(
    request: Request, chat_message: ChatMessage, agent_state: Annotated[AgentState, Depends(get_agent_state)]
) -> StreamingResponse:
    # One JSON line per event, so the page can show each tool while the agent is still working.
    await check_visitor_limit(request, agent_state)

    async def event_lines() -> AsyncIterator[bytes]:
        try:
            async for event in agent_state.refund_agent.run(chat_message.session_id, chat_message.message):
                yield event_line(event)
        except openai.APIError as error:
            yield orjson.dumps({"event": "error", "detail": gateway_error_text(error)}) + b"\n"

    return StreamingResponse(event_lines(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})


@app.post("/agent/api/reset-demo-shop")
async def reset_demo_shop(
    request: Request, agent_state: Annotated[AgentState, Depends(get_agent_state)]
) -> dict[str, int]:
    # Public on purpose: it only clears mock refunds and tickets, and it counts against the visitor's message limit.
    await check_visitor_limit(request, agent_state)
    return dataclasses.asdict(await agent_state.shop_store.reset_demo())

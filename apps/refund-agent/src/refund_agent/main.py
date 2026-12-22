import dataclasses
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

import openai
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from openai import AsyncOpenAI
from pydantic import BaseModel, Field

from refund_agent.agent_setup import PROMPT_NAME, AgentSetup
from refund_agent.agent_tools import shop_toolbox
from refund_agent.refund_agent import ChatHistory, GatewayChatModel, RefundAgent
from refund_agent.shop_store import ShopStore
from tomato_common.connections import Connections
from tomato_common.fixed_window_limiter import FixedWindowLimiter
from tomato_common.service import create_service
from tomato_common.settings import get_settings

CHAT_PAGE = (Path(__file__).parent / "static" / "chat.html").read_text()
# An eval-style retry would double the cost of a public demo, so the SDK does not retry.
GATEWAY_TIMEOUT_S = 90.0


@dataclasses.dataclass(frozen=True, slots=True)
class AgentState:
    refund_agent: RefundAgent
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
    app.state.agent = AgentState(
        refund_agent=RefundAgent(
            GatewayChatModel(openai_client, PROMPT_NAME),
            shop_toolbox(ShopStore(connections.postgres_pool)),
            ChatHistory(connections.redis_client, settings.refund_agent_history_ttl_s),
            settings.refund_agent_max_steps,
        ),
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


@app.post("/agent/api/chat")
async def chat(
    request: Request, chat_message: ChatMessage, agent_state: Annotated[AgentState, Depends(get_agent_state)]
) -> dict[str, Any]:
    # The page is public, so each visitor gets a fair share of the demo's budget.
    limit_check = await agent_state.visitor_limiter.check(request.client.host if request.client else "unknown")
    if not limit_check.allowed:
        raise HTTPException(
            429, "Too many messages from this address; try later", {"Retry-After": str(limit_check.retry_after_s)}
        )
    try:
        agent_reply = await agent_state.refund_agent.reply(chat_message.session_id, chat_message.message)
    except openai.RateLimitError as error:
        raise HTTPException(429, "The demo is busy or has used its budget; please try again later") from error
    except openai.APIError as error:
        raise HTTPException(502, f"The AI service had a problem: {type(error).__name__}") from error
    return dataclasses.asdict(agent_reply)

import asyncio
import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, Response

from gateway.chat_flow import CLIENT_CLOSED_REQUEST, ChatCompletionFlow, TomatoOptions
from gateway.errors import GatewayError
from gateway.gateway_state import GatewayState, get_gateway_state
from gateway.tracing.request_trace import RequestTrace
from tomato_common.traces import TraceStatus

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/v1/chat/completions")
async def create_chat_completion(
    request: Request,
    gateway: Annotated[GatewayState, Depends(get_gateway_state)],
    authorization: Annotated[str | None, Header()] = None,
    x_tomato_route: Annotated[str | None, Header()] = None,
    x_tomato_chaos: Annotated[str | None, Header()] = None,
    x_tomato_session: Annotated[str | None, Header()] = None,
    x_tomato_cache: Annotated[str | None, Header()] = None,
    x_tomato_prompt: Annotated[str | None, Header()] = None,
) -> Response:
    # Requests without a valid key are not traced, so key-guessing bots can't fill the trace table.
    team = await gateway.team_lookup.find_team_by_api_key(authorization)
    trace = RequestTrace(uuid.uuid4().hex, team, x_tomato_session)
    publish_trace = gateway.trace_publisher.publish
    try:
        options = TomatoOptions(
            route_name=x_tomato_route,
            session_id=x_tomato_session,
            chaos=x_tomato_chaos,
            cache=x_tomato_cache,
            prompt=x_tomato_prompt,
        )
        return await ChatCompletionFlow(gateway, team, trace).run(await request.body(), options)
    except GatewayError as error:
        error.headers["X-Tomato-Request-Id"] = trace.request_id
        if trace.experiment_arm:
            error.headers["X-Tomato-Experiment-Arm"] = trace.experiment_arm.value
        publish_trace(trace.finish(TraceStatus.ERROR, error.status_code, error.error_type, error.message))
        raise
    except asyncio.CancelledError:
        publish_trace(trace.finish(TraceStatus.CANCELLED, CLIENT_CLOSED_REQUEST))
        raise
    except Exception as error:
        logger.exception("request %s failed unexpectedly", trace.request_id)
        publish_trace(trace.finish(TraceStatus.ERROR, 500, "internal_error", type(error).__name__))
        # A clean JSON answer keeps the connection usable; an unhandled crash made the proxy fail the next caller.
        headers = {"X-Tomato-Request-Id": trace.request_id}
        raise GatewayError(500, "internal_error", "The gateway hit an unexpected error", headers) from error

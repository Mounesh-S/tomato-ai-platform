from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from gateway.gateway_state import GatewayState, get_gateway_state

# The judges' automated tests call this route: path and field names must not change.
router = APIRouter(prefix="/api/eval")


class EvalProvidersResponse(BaseModel):
    providers: list[str]


@router.get("/providers")
async def list_chaos_providers(
    gateway: Annotated[GatewayState, Depends(get_gateway_state)],
) -> EvalProvidersResponse:
    return EvalProvidersResponse(providers=list(gateway.provider_adapters))

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header

from gateway.gateway_state import GatewayState, get_gateway_state

router = APIRouter()


@router.get("/v1/models")
async def list_models(
    gateway: Annotated[GatewayState, Depends(get_gateway_state)],
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    await gateway.team_lookup.find_team_by_api_key(authorization)
    model_entries = [{"id": "auto", "object": "model", "owned_by": "tomato"}]
    model_entries += [
        {"id": model.id, "object": "model", "owned_by": model.provider}
        for model in gateway.provider_catalog.enabled_models()
    ]
    return {"object": "list", "data": model_entries}

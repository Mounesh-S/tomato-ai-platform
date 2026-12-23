from gateway.api import chat_completions, eval_hooks, models
from gateway.errors import GatewayError, gateway_error_to_response
from gateway.gateway_state import set_up_gateway
from tomato_common.service import create_service
from tomato_common.settings import get_settings

# Each request makes a few cache and ledger queries; 25 keeps a burst of 50 streams from queueing for one.
app = create_service("gateway", health_path="/healthz", postgres_pool_size=25, setup=set_up_gateway)
app.add_exception_handler(GatewayError, gateway_error_to_response)
app.include_router(chat_completions.router)
app.include_router(models.router)

if get_settings().eval_hooks_enabled:
    app.include_router(eval_hooks.router)

from control_plane import eval_hooks, evals, metrics, prompts
from tomato_common.service import create_service
from tomato_common.settings import get_settings

app = create_service("control-plane", health_path="/api/health", postgres_pool_size=5)
app.include_router(metrics.router)
app.include_router(prompts.router)
app.include_router(evals.router)

if get_settings().eval_hooks_enabled:
    app.include_router(eval_hooks.router)

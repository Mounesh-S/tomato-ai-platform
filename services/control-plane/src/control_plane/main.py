from control_plane import (
    admin_auth,
    admin_experiments,
    admin_metrics,
    admin_shadow,
    admin_teams,
    eval_hooks,
    evals,
    metrics,
    prompts,
)
from tomato_common.service import create_service
from tomato_common.settings import get_settings

app = create_service("control-plane", health_path="/api/health", postgres_pool_size=5)
app.include_router(metrics.router)
app.include_router(prompts.router)
app.include_router(evals.router)
app.include_router(admin_auth.router)
app.include_router(admin_metrics.router)
app.include_router(admin_teams.router)
app.include_router(admin_experiments.router)
app.include_router(admin_shadow.router)

if get_settings().eval_hooks_enabled:
    app.include_router(eval_hooks.router)

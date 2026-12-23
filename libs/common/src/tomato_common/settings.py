from functools import lru_cache
from pathlib import Path
from typing import TypedDict

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class PostgresConnectArgs(TypedDict):
    host: str
    port: int
    database: str
    user: str
    password: str


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    db_host: str = "postgres"
    db_port: int = 5432
    db_name: str = "tomato"
    db_user: str = "tomato_app"
    db_password: SecretStr = SecretStr("")
    # The app's own login, which migrations (run as the owner) grant rights to.
    app_db_user: str = ""

    redis_host: str = "redis"
    redis_port: int = 6379
    redis_user: str = "app"
    redis_password: SecretStr = SecretStr("")

    providers_file: Path = Path("/app/config/providers.yaml")
    eval_hooks_enabled: bool = Field(default=False, validation_alias="TOMATO_EVAL_HOOKS")
    mock_providers_enabled: bool = Field(default=False, validation_alias="TOMATO_ENABLE_MOCK")
    mock_latency_ms: int = 50

    # Config changes reach gateways through the version poll; the TTL is only a safety net.
    key_cache_ttl_s: float = 60.0
    config_poll_interval_s: float = 2.0
    provider_connect_timeout_s: float = 5.0
    provider_max_connections: int = 200
    request_deadline_s: float = 90.0
    stream_first_chunk_timeout_s: float = 10.0
    # X-Tomato-Chaos only affects the request that carries it; turn off outside test deployments.
    chaos_header_enabled: bool = Field(default=True, validation_alias="TOMATO_ALLOW_CHAOS")

    breaker_window_s: int = 30
    breaker_min_requests: int = 5
    breaker_failure_ratio: float = 0.5
    breaker_open_s: float = 30.0

    default_rpm: int = 600
    eval_team_limit_per_hour: int = 200
    # Worst-case completion size reserved against budgets when a request sets no max_tokens.
    default_reserved_completion_tokens: int = 1024
    max_reserved_completion_tokens: int = 32_768
    reservation_ttl_s: int = 300
    default_route_strategy: str = "cheapest"
    default_route_timeout_ms: int = 30_000
    default_route_max_retries: int = 2
    default_cache_threshold: float = 0.92
    default_cache_ttl_s: int = 3600
    # Answers asked for with more randomness than this are not reused.
    cache_max_temperature: float = 0.7
    cache_cleanup_interval_s: float = 600.0
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_model_dir: Path = Path("/app/models")
    embedding_threads: int = 2
    # About 6 ms each on 2 CPUs, so at most ~12 ms of waiting before the cache steps aside.
    embedding_max_pending: int = 2
    shadow_timeout_s: float = 30.0
    # All teams together, per UTC day; 0 turns the cap off. Set it on any public deployment.
    platform_daily_budget_inr: float = 0.0
    # Shadow calls in flight per gateway; beyond this a sampled request is simply not shadowed.
    shadow_max_in_flight: int = 4

    # MCP server: off while the token is empty; the public domain is added to the allowed Host headers.
    mcp_token: SecretStr = SecretStr("")
    site_address: str = ""
    http_port: int = Field(default=8080, validation_alias="TOMATO_HTTP_PORT")

    gateway_internal_url: str = "http://gateway:8000"
    eval_concurrency: int = 4
    eval_call_timeout_s: float = 90.0
    eval_poll_interval_s: float = 1.0
    eval_runner_rpm: int = 600

    control_plane_internal_url: str = "http://control-plane:8000"

    # Admin console: off while ADMIN_PASSWORD is empty.
    admin_password: SecretStr = SecretStr("")
    admin_session_ttl_s: int = 8 * 3600
    admin_login_attempts_per_window: int = 10
    admin_login_window_s: int = 600
    refund_agent_team: str = "refund-agent"
    refund_agent_rpm: int = 120
    # Caps what the public demo page can spend in a month.
    refund_agent_budget_inr: float = 100.0
    # The three models that got all five demo cases right (23 Dec), on two providers, so one
    # exhausted free quota doesn't stall the chat. gemini-3.1-flash-lite looped to the step limit.
    refund_agent_strategy: str = "fastest"
    refund_agent_models: list[str] = ["groq/qwen3.8-27b", "groq/gpt-oss-120b", "gemini-3.5-flash-lite"]
    refund_agent_max_steps: int = 6
    refund_agent_history_ttl_s: int = 3600
    refund_agent_messages_per_hour: int = 60

    def postgres_connect_args(self) -> PostgresConnectArgs:
        return PostgresConnectArgs(
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
            user=self.db_user,
            password=self.db_password.get_secret_value(),
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()

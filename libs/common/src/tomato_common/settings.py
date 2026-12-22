from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    db_host: str = "postgres"
    db_port: int = 5432
    db_name: str = "tomato"
    db_user: str = "tomato_app"
    db_password: SecretStr = SecretStr("")

    redis_host: str = "redis"
    redis_port: int = 6379
    redis_user: str = "app"
    redis_password: SecretStr = SecretStr("")


@lru_cache
def get_settings() -> Settings:
    return Settings()

from functools import lru_cache
from typing import TypedDict

from pydantic import SecretStr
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

    redis_host: str = "redis"
    redis_port: int = 6379
    redis_user: str = "app"
    redis_password: SecretStr = SecretStr("")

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
